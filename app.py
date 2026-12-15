from __future__ import annotations

import base64
import configparser
import hashlib
import http.cookiejar
import html
import io
import json
import math
import mimetypes
import os
import queue as queue_mod
import re
import secrets
import signal
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import time
import threading
import zipfile
from urllib import error as urllib_error
from urllib import parse as urllib_parse
from urllib import request as urllib_request
from contextlib import closing, nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Optional, Tuple
from zoneinfo import ZoneInfo

from flask import (
    Flask,
    abort,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from flask_login import (
    LoginManager,
    UserMixin,
    current_user,
    login_required,
    login_user,
    logout_user,
)
from werkzeug.security import check_password_hash, generate_password_hash

from functools import lru_cache

import slicer_options
import slice_materials
import printer_filaments
import filament_profiles
import slice_geometry
import slice_paint
import slice_project
import slice_project_api
import slice_progress
import printer_store
from tracking_providers import TrackingLookupResult, fetch_tracking, normalize_tracking_number

try:
    from cryptography.fernet import Fernet, InvalidToken as FernetInvalidToken
except Exception:
    Fernet = None
    FernetInvalidToken = Exception

try:
    from PIL import Image, ImageDraw, ImageFont, ImageOps
except Exception:
    Image = None
    ImageDraw = None
    ImageFont = None
    ImageOps = None

try:
    from pillow_heif import register_heif_opener
except Exception:
    register_heif_opener = None

try:
    from pypdf import PdfReader, PdfWriter
    from pypdf.annotations import Link as PdfLink
    from pypdf.generic import Fit as PdfFit
except Exception:
    PdfReader = None
    PdfWriter = None
    PdfLink = None
    PdfFit = None

try:
    import cloudscraper
except Exception:
    cloudscraper = None

ROOT_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("DATA_DIR", ROOT_DIR / "data")).resolve()
_UPLOAD_ROOT_ENV = str(os.getenv("UPLOAD_ROOT", os.getenv("UPLOAD_DIR", "")) or "").strip()
_TUS_TMP_DIR_ENV = str(os.getenv("TUS_TMP_DIR", "") or "").strip()
_THUMBS_DIR_ENV = str(os.getenv("THUMBS_DIR", os.getenv("THUMB_DIR", "")) or "").strip()
BAMBU_DIR = DATA_DIR / "bambu"
BAMBU_SLICE_DEBUG_DIR = BAMBU_DIR / "slice-debug"
BAMBU_EFFECTIVE_PROFILE_DIR = BAMBU_DIR / "effective-profiles"
UPLOAD_ROOT = Path(_UPLOAD_ROOT_ENV or str(DATA_DIR / "uploads")).resolve()
TUS_TMP_DIR = Path(_TUS_TMP_DIR_ENV or str(UPLOAD_ROOT / ".tus_uploads")).resolve()
THUMBS_DIR = Path(_THUMBS_DIR_ENV or str(DATA_DIR / "thumbs")).resolve()
FILE_ATTACHMENTS_DIR = DATA_DIR / "file_attachments"
PRINT_READY_PROJECT_UPLOADS_DIR = DATA_DIR / "print_ready_project_uploads"
PRINT_READY_PROJECT_FILES_FOLDER_NAME = "Project files"
DB_PATH = DATA_DIR / "fjord3d.db"
INSTALL_STATE_PATH = DATA_DIR / "fjord3d.install.json"
# Existing data is authoritative; a rename must never open an empty library.
if not DB_PATH.exists() and (DATA_DIR / "fjordshare.db").exists():
    DB_PATH = DATA_DIR / "fjordshare.db"
if not INSTALL_STATE_PATH.exists() and (DATA_DIR / "fjordshare.install.json").exists():
    INSTALL_STATE_PATH = DATA_DIR / "fjordshare.install.json"
INSTALL_STATE_LOCK = threading.Lock()
SLICER_PROFILE_DIR = BAMBU_DIR / "profiles"
BAMBU_SLICED_DIR = BAMBU_DIR / "sliced"
SLICER_PROFILE_PRINTER_DIR = SLICER_PROFILE_DIR / "printer_profiles"
SLICER_PROFILE_PRINT_SETTINGS_DIR = SLICER_PROFILE_DIR / "printer_print_settings"
SLICER_PROFILE_FILAMENT_DIR = SLICER_PROFILE_DIR / "filament_profiles"
SLICER_PROFILE_CONFIG_DIR = SLICER_PROFILE_DIR / "config_bundle"
SLICER_PROFILE_MACHINE_PATH = SLICER_PROFILE_PRINTER_DIR / "machine.json"
SLICER_PROFILE_PROCESS_PATH = SLICER_PROFILE_PRINT_SETTINGS_DIR / "process.json"
SLICER_PROFILE_FILAMENT_PATH = SLICER_PROFILE_FILAMENT_DIR / "filament.json"
SLICER_PROFILE_CONFIG_PATH = SLICER_PROFILE_CONFIG_DIR / "config.ini"
SLICER_PROFILE_LEGACY_MACHINE_PATH = SLICER_PROFILE_DIR / "machine.json"
SLICER_PROFILE_LEGACY_PROCESS_PATH = SLICER_PROFILE_DIR / "process.json"
SLICER_PROFILE_LEGACY_FILAMENT_PATH = SLICER_PROFILE_DIR / "filament.json"
SLICER_PROFILE_LEGACY_CONFIG_PATH = SLICER_PROFILE_DIR / "config.ini"
SLICER_PROFILE_ALLOWED_CONFIG_EXTS = {".ini", ".cfg", ".conf", ".txt"}
SLICER_PROFILE_MAX_BYTES = int(str(os.getenv("SLICER_PROFILE_MAX_BYTES", str(5 * 1024 * 1024))) or str(5 * 1024 * 1024))
SLICER_PLATE_ASSET_DIR = ROOT_DIR / "static" / "slicer-plates"
SLICER_PLATE_ASSET_ALLOWED_EXTS = {".stl", ".obj", ".glb", ".gltf", ".3mf", ".lys", ".lyt", ".pwscene"}
PREVIEW_MODELS_DIR = DATA_DIR / "previews"

PERMISSION_RANK = {"view": 1, "upload": 2, "manage": 3}
RANK_PERMISSION = {v: k for (k, v) in PERMISSION_RANK.items()}
FOLDER_KIND_USER = "user"
FOLDER_KIND_APP_DAILY = "app_daily"
APP_TIMEZONE = os.getenv("APP_TIMEZONE", "Europe/Copenhagen").strip() or "Europe/Copenhagen"
DATE_FOLDER_RE = re.compile(r"^(?:\d{2}-\d{2}-\d{4}|\d{4}-\d{2}-\d{2})$")
DEFAULT_SMS_COUNTRY_CODE = str(os.getenv("DEFAULT_SMS_COUNTRY_CODE", "+45")).strip() or "+45"
SMS_SETTING_ENABLED_KEY = "sms_gateway_enabled"
SMS_SETTING_TOKEN_KEY = "sms_gateway_token"  # legacy plaintext key
SMS_SETTING_TOKEN_ENC_KEY = "sms_gateway_token_enc"
SMS_SETTING_SENDER_KEY = "sms_gateway_sender"
MAKERWORLD_SETTING_USERNAME_KEY = "makerworld_username"
MAKERWORLD_SETTING_PASSWORD_KEY = "makerworld_password"  # legacy plaintext key
MAKERWORLD_SETTING_PASSWORD_ENC_KEY = "makerworld_password_enc"
SMS_SENDER_MAX_LENGTH = 11
SMS_VERIFICATION_TTL_SECONDS = 60
SMS_ONBOARDING_ENABLED = False
SMS_TOKEN_ENCRYPTION_KEY = str(os.getenv("SMS_TOKEN_ENCRYPTION_KEY", "") or "").strip()
MAKERWORLD_CREDENTIALS_ENCRYPTION_KEY = str(os.getenv("MAKERWORLD_CREDENTIALS_ENCRYPTION_KEY", "") or "").strip()
SMS_GATEWAY_URL = "https://gatewayapi.com/rest/mtsms"
try:
    TRACKING_LABEL_PDF_MAX_BYTES = int(str(os.getenv("TRACKING_LABEL_PDF_MAX_BYTES", str(8 * 1024 * 1024))) or str(8 * 1024 * 1024))
except Exception:
    TRACKING_LABEL_PDF_MAX_BYTES = 8 * 1024 * 1024
TRACKING_LABEL_PDF_MAX_BYTES = max(64 * 1024, min(32 * 1024 * 1024, TRACKING_LABEL_PDF_MAX_BYTES))
try:
    TRACKING_LABEL_PDF_MAX_PAGES = int(str(os.getenv("TRACKING_LABEL_PDF_MAX_PAGES", "8")) or "8")
except Exception:
    TRACKING_LABEL_PDF_MAX_PAGES = 8
TRACKING_LABEL_PDF_MAX_PAGES = max(1, min(40, TRACKING_LABEL_PDF_MAX_PAGES))
TRACKING_LABEL_GS1_RE = re.compile(r"\(\s*00\s*\)\s*([0-9\s\-]{16,48})", re.IGNORECASE)
TRACKING_LABEL_DIGIT_BLOCK_RE = re.compile(r"\d(?:[\s\-]*\d){15,23}")
TRACKING_SHARE_TRANSLATE_LANGS = {"da", "en", "fr"}
TRACKING_SHARE_TRANSLATE_URL = "https://translate.googleapis.com/translate_a/single"
try:
    TRACKING_SHARE_TRANSLATE_TIMEOUT_SEC = int(str(os.getenv("TRACKING_SHARE_TRANSLATE_TIMEOUT_SEC", "10")) or "10")
except Exception:
    TRACKING_SHARE_TRANSLATE_TIMEOUT_SEC = 10
TRACKING_SHARE_TRANSLATE_TIMEOUT_SEC = max(3, min(30, TRACKING_SHARE_TRANSLATE_TIMEOUT_SEC))
TRACKING_SHARE_TRANSLATE_MAX_TEXTS = 80
TRACKING_SHARE_TRANSLATE_MAX_TEXT_LEN = 280
TRACKING_SHARE_TRANSLATE_MAX_TOTAL_CHARS = 8000
TRACKING_SHARE_TRANSLATE_CACHE_MAX_ITEMS = 5000
TRACKING_SHARE_TRANSLATE_CACHE: dict[tuple[str, str], str] = {}
TRACKING_SHARE_TRANSLATE_CACHE_LOCK = threading.Lock()
USER_LANGUAGE_OPTIONS = (
    ("da", "Dansk"),
    ("en", "English"),
    ("fr", "Français"),
)
USER_LANGUAGE_CODES = {code for code, _label in USER_LANGUAGE_OPTIONS}
DEFAULT_USER_LANGUAGE = "da"

THREE_D_EXTENSIONS = {".glb", ".gltf", ".stl", ".obj", ".ply", ".3mf", ".fbx", ".step", ".stp", ".lys", ".lyt", ".pwscene"}
THREE_D_VIEWER_EXTENSIONS = {".glb", ".gltf", ".stl", ".obj", ".3mf"}
THREE_D_THUMBNAIL_EXTENSIONS = {".glb", ".gltf"}
THUMBABLE_3D_EXTENSIONS = {".3mf", ".glb", ".gltf", ".stl", ".obj", ".step", ".stp", ".lys", ".lyt", ".pwscene"}
PRIMARY_3D_MODEL_UPLOAD_ALLOWED_EXTS = {".step", ".3mf", ".stl", ".obj", ".lys", ".lyt", ".pwscene"}
PRIMARY_3D_UPLOAD_ALLOWED_EXTS = {*PRIMARY_3D_MODEL_UPLOAD_ALLOWED_EXTS, ".zip"}
PRIMARY_3D_MODEL_UPLOAD_ALLOWED_LABEL = ".stl, .step, .3mf, .obj, .lys, .lyt og .pwscene"
PRIMARY_3D_UPLOAD_ALLOWED_LABEL = ".stl, .step, .zip, .3mf, .obj, .lys, .lyt og .pwscene"
PRESUPPORTED_SORT_FOLDER_NAME = "Presupported"
PRESUPPORTED_SORT_NAME_RE = re.compile(
    r"(?:^|\s)(?:pre\s*support(?:ed|s|et|eret)?|presupport(?:ed|s|et|eret)?|support(?:ed|s|et|eret|er)?)(?:\s|$)",
    re.IGNORECASE,
)
THUMB_RENDER_FACE_LIMIT = 200_000
THUMB_SIZE_PX = int(str(os.getenv("THUMB_SIZE_PX", "320")) or "320")
THUMB_FAST_SIZE_PX = int(str(os.getenv("THUMB_FAST_SIZE_PX", "220")) or "220")
THUMB_FAST_SIZE_PX = max(96, min(THUMB_SIZE_PX, THUMB_FAST_SIZE_PX))
try:
    THUMB_FAST_RENDER_FACE_LIMIT = int(str(os.getenv("THUMB_FAST_RENDER_FACE_LIMIT", "35000")) or "35000")
except Exception:
    THUMB_FAST_RENDER_FACE_LIMIT = 35_000
THUMB_FAST_RENDER_FACE_LIMIT = max(5_000, min(THUMB_RENDER_FACE_LIMIT, THUMB_FAST_RENDER_FACE_LIMIT))
THUMB_DETAIL_PASS_ENABLED = str(os.getenv("THUMB_DETAIL_PASS_ENABLED", "1")).strip().lower() in {"1", "true", "yes", "on"}
try:
    THUMB_WORKER_COUNT = int(str(os.getenv("THUMB_WORKER_COUNT", "2")) or "2")
except Exception:
    THUMB_WORKER_COUNT = 2
THUMB_WORKER_COUNT = max(1, min(4, THUMB_WORKER_COUNT))
try:
    THUMB_DEFER_MAX_SECONDS = int(str(os.getenv("THUMB_DEFER_MAX_SECONDS", str(12 * 60 * 60))) or str(12 * 60 * 60))
except Exception:
    THUMB_DEFER_MAX_SECONDS = 12 * 60 * 60
THUMB_DEFER_MAX_SECONDS = max(60, min(7 * 24 * 60 * 60, THUMB_DEFER_MAX_SECONDS))
try:
    THUMB_MESH_RENDER_MAX_BYTES = int(str(os.getenv("THUMB_MESH_RENDER_MAX_BYTES", str(512 * 1024 * 1024))) or str(512 * 1024 * 1024))
except Exception:
    THUMB_MESH_RENDER_MAX_BYTES = 512 * 1024 * 1024
THUMB_MESH_RENDER_MAX_BYTES = max(0, min(50 * 1024 * 1024 * 1024, THUMB_MESH_RENDER_MAX_BYTES))
THUMB_RENDER_STYLE_VERSION = "11"
FOLDER_PREVIEW_THUMB_LIMIT = 4
THREEMF_THUMBNAIL_MAX_IMAGE_BYTES = 32 * 1024 * 1024
LYS_MANIFEST_READ_BYTES = 2 * 1024 * 1024
SLICABLE_3D_EXTENSIONS = {".stl", ".3mf"}
BAMBUSTUDIO_BIN = str(os.getenv("BAMBUSTUDIO_BIN", "bambu-studio")).strip() or "bambu-studio"
BAMBUSTUDIO_CONFIG_PATH = str(os.getenv("BAMBUSTUDIO_CONFIG_PATH", "")).strip()
BAMBUSTUDIO_PROFILE_ROOT = str(os.getenv("BAMBUSTUDIO_PROFILE_ROOT", "")).strip()
BAMBUSTUDIO_PRINTER_PROFILES = str(os.getenv("BAMBUSTUDIO_PRINTER_PROFILES", "")).strip()
BAMBUSTUDIO_PRINT_PROFILES = str(os.getenv("BAMBUSTUDIO_PRINT_PROFILES", "")).strip()
BAMBUSTUDIO_FILAMENT_PROFILES = str(os.getenv("BAMBUSTUDIO_FILAMENT_PROFILES", "")).strip()
BAMBUSTUDIO_LOAD_SETTINGS = str(os.getenv("BAMBUSTUDIO_LOAD_SETTINGS", "")).strip()
BAMBUSTUDIO_LOAD_FILAMENTS = str(os.getenv("BAMBUSTUDIO_LOAD_FILAMENTS", "")).strip()
BAMBUSTUDIO_ALLOW_PROFILE_FALLBACK = str(os.getenv("BAMBUSTUDIO_ALLOW_PROFILE_FALLBACK", "0")).strip().lower() in {"1", "true", "yes", "on"}
BAMBUSTUDIO_FAST_PRINTER_PROFILE = str(os.getenv("BAMBUSTUDIO_FAST_PRINTER_PROFILE", "Bambu Lab H2S 0.4 nozzle")).strip()
BAMBUSTUDIO_FAST_PRINT_PROFILE = str(os.getenv("BAMBUSTUDIO_FAST_PRINT_PROFILE", "0.20mm Standard @BBL H2S")).strip()
BAMBUSTUDIO_FAST_FILAMENT_PROFILE = str(os.getenv("BAMBUSTUDIO_FAST_FILAMENT_PROFILE", "Bambu ABS @BBL H2S")).strip()
SLICING_DISABLED = str(os.getenv("SLICING_DISABLED", "0")).strip().lower() in {"1", "true", "yes", "on"}
BAMBUSTUDIO_SLICE_DEBUG_ALWAYS = str(os.getenv("BAMBUSTUDIO_SLICE_DEBUG_ALWAYS", "0")).strip().lower() in {"1", "true", "yes", "on"}
BAMBUSTUDIO_SLICE_DEBUG_MAX_EVENTS = 400
try:
    BAMBUSTUDIO_SLICE_DEBUG_MAX_FILES = int(str(os.getenv("BAMBUSTUDIO_SLICE_DEBUG_MAX_FILES", "200")) or "200")
except Exception:
    BAMBUSTUDIO_SLICE_DEBUG_MAX_FILES = 200
BAMBUSTUDIO_SLICE_DEBUG_MAX_FILES = max(20, min(2000, BAMBUSTUDIO_SLICE_DEBUG_MAX_FILES))
SLICER_PRINTER_BED_MAP_SETTING_KEY = "slicer_printer_bed_map_v1"
SLICER_PRINTER_BED_HIDDEN_SETTING_KEY = "slicer_printer_bed_hidden_v1"
try:
    BAMBUSTUDIO_TIMEOUT_SEC = max(60, int(str(os.getenv("BAMBUSTUDIO_TIMEOUT_SEC", "1800")) or "1800"))
except Exception:
    BAMBUSTUDIO_TIMEOUT_SEC = 1800
try:
    _attempt_timeout_default = min(BAMBUSTUDIO_TIMEOUT_SEC, 420)
    BAMBUSTUDIO_ATTEMPT_TIMEOUT_SEC = max(
        30,
        int(str(os.getenv("BAMBUSTUDIO_ATTEMPT_TIMEOUT_SEC", str(_attempt_timeout_default))) or str(_attempt_timeout_default)),
    )
except Exception:
    BAMBUSTUDIO_ATTEMPT_TIMEOUT_SEC = min(BAMBUSTUDIO_TIMEOUT_SEC, 420)
try:
    BAMBUSTUDIO_MAX_RETRY_EVENTS = max(1, int(str(os.getenv("BAMBUSTUDIO_MAX_RETRY_EVENTS", "12")) or "12"))
except Exception:
    BAMBUSTUDIO_MAX_RETRY_EVENTS = 12
FILE_ATTACHMENT_MAX_BYTES = int(str(os.getenv("FILE_ATTACHMENT_MAX_BYTES", str(20 * 1024 * 1024))) or str(20 * 1024 * 1024))
FILE_ATTACHMENT_ALLOWED_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif"}
FILE_ATTACHMENT_MIME_TO_EXT = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
    "image/avif": ".avif",
}
FILE_ATTACHMENT_HEIC_EXTS = {".heic", ".heif"}
FILE_ATTACHMENT_HEIC_MIME_TYPES = {
    "image/heic",
    "image/heif",
    "image/heic-sequence",
    "image/heif-sequence",
    "application/heic",
    "application/heif",
}
PRINT_READY_PROJECT_FILE_ALLOWED_EXTS = {".3mf", ".stl", ".lys", ".lyt", ".pwscene"}
PRINT_READY_PROJECT_FILE_ALLOWED_LABEL = ".3mf, .stl, .lys, .lyt og .pwscene"
try:
    PRINT_READY_PROJECT_FILE_MAX_BYTES = int(
        str(os.getenv("PRINT_READY_PROJECT_FILE_MAX_BYTES", str(1024 * 1024 * 1024))) or str(1024 * 1024 * 1024)
    )
except Exception:
    PRINT_READY_PROJECT_FILE_MAX_BYTES = 1024 * 1024 * 1024
PRINT_READY_PROJECT_FILE_MAX_BYTES = max(1024 * 1024, min(10 * 1024 * 1024 * 1024, PRINT_READY_PROJECT_FILE_MAX_BYTES))
ZIP_UPLOAD_MAX_FILES = int(str(os.getenv("ZIP_UPLOAD_MAX_FILES", "10000")) or "10000")
ZIP_UPLOAD_MAX_UNCOMPRESSED_BYTES = int(str(os.getenv("ZIP_UPLOAD_MAX_UNCOMPRESSED_BYTES", str(2 * 1024 * 1024 * 1024))) or str(2 * 1024 * 1024 * 1024))
try:
    ZIP_UPLOAD_MAX_COMPRESSION_RATIO = float(str(os.getenv("ZIP_UPLOAD_MAX_COMPRESSION_RATIO", "1000")) or "1000")
except Exception:
    ZIP_UPLOAD_MAX_COMPRESSION_RATIO = 1000.0
ZIP_UPLOAD_MAX_COMPRESSION_RATIO = max(0.0, min(100000.0, ZIP_UPLOAD_MAX_COMPRESSION_RATIO))
ZIP_UPLOAD_ALLOWED_COMPRESSION_METHODS = {
    zipfile.ZIP_STORED,
    zipfile.ZIP_DEFLATED,
    getattr(zipfile, "ZIP_BZIP2", -1),
    getattr(zipfile, "ZIP_LZMA", -1),
}
ZIP_UPLOAD_ALLOWED_COMPRESSION_METHODS.discard(-1)
_startup_build = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
APP_BUILD = str(os.getenv("APP_BUILD", _startup_build)).strip() or _startup_build
UI_VERSION_MARKER = str(os.getenv("UI_VERSION_MARKER", "TMP-2026-04-12-07")).strip() or "TMP-2026-04-12-07"
try:
    SQLITE_TIMEOUT_SEC = float(str(os.getenv("SQLITE_TIMEOUT_SEC", "15")) or "15")
except Exception:
    SQLITE_TIMEOUT_SEC = 15.0
SQLITE_TIMEOUT_SEC = max(2.0, min(120.0, SQLITE_TIMEOUT_SEC))
SQLITE_BUSY_TIMEOUT_MS = int(SQLITE_TIMEOUT_SEC * 1000)
try:
    STARTUP_RETRY_ATTEMPTS = int(str(os.getenv("STARTUP_RETRY_ATTEMPTS", "24")) or "24")
except Exception:
    STARTUP_RETRY_ATTEMPTS = 24
STARTUP_RETRY_ATTEMPTS = max(1, min(120, STARTUP_RETRY_ATTEMPTS))
try:
    STARTUP_RETRY_DELAY_SEC = float(str(os.getenv("STARTUP_RETRY_DELAY_SEC", "5")) or "5")
except Exception:
    STARTUP_RETRY_DELAY_SEC = 5.0
STARTUP_RETRY_DELAY_SEC = max(1.0, min(30.0, STARTUP_RETRY_DELAY_SEC))
ACTIVITY_LOG_LIMIT_DEFAULT = 200
ACTIVITY_LOG_LIMIT_MAX = 1000
ACTIVITY_KIND_LABELS = {
    "upload": "Upload",
    "thumbnail": "Thumbnail",
    "slice": "Slice",
    "zip": "ZIP",
    "delete": "Slet",
    "folder": "Mappe",
    "sms": "SMS",
    "tracking": "Tracking",
    "system": "System",
}

HEIC_CONVERSION_AVAILABLE = bool(Image and ImageOps and register_heif_opener)
if HEIC_CONVERSION_AVAILABLE:
    try:
        register_heif_opener()
    except Exception:
        HEIC_CONVERSION_AVAILABLE = False

THUMB_QUEUE: "queue_mod.Queue[int]" = queue_mod.Queue()
THUMB_QUEUE_LOCK = threading.Lock()
THUMB_QUEUED_IDS: set[int] = set()
THUMB_DETAIL_QUEUE: "queue_mod.Queue[int]" = queue_mod.Queue()
THUMB_DETAIL_QUEUE_LOCK = threading.Lock()
THUMB_DETAIL_QUEUED_IDS: set[int] = set()
THUMB_CANCEL_LOCK = threading.Lock()
THUMB_CANCELLED_IDS: set[int] = set()
THUMB_WORKER_LOCK = threading.Lock()
THUMB_WORKER_STARTED = False
THUMB_DETAIL_WORKER_LOCK = threading.Lock()
THUMB_DETAIL_WORKER_STARTED = False
THUMB_DEFER_LOCK = threading.Lock()
THUMB_DEFER_TOKENS: dict[str, float] = {}
SLICE_WAKE = threading.Event()
_slice_context = threading.local()
SLICE_WORKER_LOCK = threading.Lock()
SLICE_WORKER_STARTED = False
ZIP_EXTRACT_QUEUE: "queue_mod.Queue[Dict[str, Any]]" = queue_mod.Queue()
ZIP_EXTRACT_WORKER_LOCK = threading.Lock()
ZIP_EXTRACT_WORKER_STARTED = False


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def app_timezone() -> Any:
    try:
        return ZoneInfo(APP_TIMEZONE)
    except Exception:
        return datetime.now().astimezone().tzinfo or timezone.utc


def now_local() -> datetime:
    return datetime.now(app_timezone())


def format_local_datetime(raw: Any) -> str:
    dt = parse_iso_or_none(raw)
    if dt is None:
        return str(raw or "-")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(app_timezone())
    return local.strftime("%d-%m-%Y %H:%M")


def parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


SCALE_UP_UNITS = {"%", "mm", "cm", "m"}


def normalize_scale_up_unit(raw: Any) -> str:
    unit = str(raw or "%").strip()
    return unit if unit in SCALE_UP_UNITS else "%"


def normalize_scale_up_value(raw: Any) -> str:
    text = str(raw or "").strip().replace(",", ".")
    if not text:
        return ""
    try:
        value = Decimal(text)
    except (InvalidOperation, ValueError):
        raise ValueError("Angiv hvor meget større filen skal printes.")
    if not value.is_finite() or value <= 0:
        raise ValueError("Angiv hvor meget større filen skal printes.")
    normalized = format(value.normalize(), "f")
    if "." in normalized:
        normalized = normalized.rstrip("0").rstrip(".")
    return normalized or "0"


def normalize_scale_up_payload(body: dict[str, Any]) -> tuple[int, str, str]:
    enabled = 1 if parse_bool(body.get("scale_up_enabled")) else 0
    unit = normalize_scale_up_unit(body.get("scale_up_unit"))
    if not enabled:
        return 0, "", unit
    value = normalize_scale_up_value(body.get("scale_up_value"))
    if not value:
        raise ValueError("Angiv hvor meget større filen skal printes.")
    return 1, value, unit


def scale_up_label(row: sqlite3.Row) -> str:
    if not bool(int(row["scale_up_enabled"] or 0)):
        return ""
    value = str(row["scale_up_value"] or "").strip()
    if not value:
        return ""
    return f"{value} {normalize_scale_up_unit(row['scale_up_unit'])}"


def print_info_with_scale(row: sqlite3.Row) -> str:
    parts: list[str] = []
    note = str(row["note"] or "").strip()
    if note:
        parts.append(note)
    scale = scale_up_label(row)
    if scale:
        parts.append(f"Større: {scale}")
    link_url = _print_ready_external_url(row)
    if link_url:
        source = _print_ready_external_source(row)
        label = f"Link ({source})" if source else "Link"
        parts.append(f"{label}: {link_url}")
    model_link_url = _model_link_url_from_row(row)
    if model_link_url:
        model_source = _model_link_source_from_row(row)
        model_label = f"Model-link ({model_source})" if model_source else "Model-link"
        parts.append(f"{model_label}: {model_link_url}")
    return " | ".join(parts)


def _slicer_profile_dirs() -> dict[str, Path]:
    return {
        "machine": SLICER_PROFILE_PRINTER_DIR,
        "process": SLICER_PROFILE_PRINT_SETTINGS_DIR,
        "filament": SLICER_PROFILE_FILAMENT_DIR,
        "config": SLICER_PROFILE_CONFIG_DIR,
    }


def _slicer_profile_allowed_exts(kind: str) -> set[str]:
    key = str(kind or "").strip().lower()
    if key in {"machine", "process", "filament"}:
        return {".json"}
    if key == "config":
        return set(SLICER_PROFILE_ALLOWED_CONFIG_EXTS)
    return set()


def _slicer_profile_name_keys(kind: str) -> tuple[str, ...]:
    key = str(kind or "").strip().lower()
    if key == "machine":
        return ("printer_settings_id", "name", "inherits", "setting_id")
    if key == "process":
        return ("inherits", "print_settings_id", "process_settings_id", "setting_id", "name")
    if key == "filament":
        return ("filament_settings_id", "setting_id", "name", "inherits", "filament_id")
    return ("name", "inherits", "setting_id")


def _slicer_profile_name_from_value(value: Any) -> str:
    if isinstance(value, str) and value.strip():
        return value.strip()

    if isinstance(value, (list, tuple)):
        for item in value:
            parsed = _slicer_profile_name_from_value(item)
            if parsed:
                return parsed
        return ""

    if isinstance(value, dict):
        for key in (
            "name",
            "id",
            "value",
            "setting_id",
            "printer_settings_id",
            "print_settings_id",
            "filament_settings_id",
            "inherits",
        ):
            parsed = _slicer_profile_name_from_value(value.get(key))
            if parsed:
                return parsed

    return ""


def _slicer_profile_names_from_value(value: Any) -> list[str]:
    names: list[str] = []

    def _walk(node: Any) -> None:
        if isinstance(node, str):
            text = node.strip()
            if text:
                names.append(text)
            return

        if isinstance(node, (list, tuple, set)):
            for item in node:
                _walk(item)
            return

        if isinstance(node, dict):
            # Prefer explicit inheritance/value keys when payload uses structured entries.
            for key in (
                "inherits",
                "from",
                "name",
                "id",
                "value",
                "setting_id",
                "printer_settings_id",
                "print_settings_id",
                "filament_settings_id",
            ):
                if key in node:
                    _walk(node.get(key))

    _walk(value)
    return _dedupe_preserve_order(name for name in names if str(name or "").strip())


def _slicer_profile_json_type(kind: str) -> str:
    key = str(kind or "").strip().lower()
    if key in {"machine", "process", "filament"}:
        return key
    return ""


def _read_upload_json_payload(upload: Any) -> Optional[dict[str, Any]]:
    stream = getattr(upload, "stream", None)
    if stream is None:
        return None

    pos = 0
    text = ""
    try:
        pos = int(stream.tell())
    except Exception:
        pos = 0

    try:
        stream.seek(0)
        raw = stream.read()
        if isinstance(raw, bytes):
            text = raw.decode("utf-8-sig", errors="ignore")
        else:
            text = str(raw)
    except Exception:
        text = ""
    finally:
        try:
            stream.seek(pos)
        except Exception:
            pass

    if not text:
        return None

    try:
        payload = json.loads(text)
    except Exception:
        return None

    if not isinstance(payload, dict):
        return None

    return payload


def _extract_slicer_profile_name_from_payload(payload: dict[str, Any], kind: str) -> str:
    for field in _slicer_profile_name_keys(kind):
        value = payload.get(field)
        parsed = _slicer_profile_name_from_value(value)
        if parsed:
            return parsed
    return ""


def _extract_slicer_profile_name_from_upload_json(upload: Any, kind: str) -> str:
    payload = _read_upload_json_payload(upload)
    if payload is None:
        return ""
    return _extract_slicer_profile_name_from_payload(payload, kind)


def _normalize_uploaded_profile_json_bytes(payload: dict[str, Any], kind: str) -> bytes:
    normalized = dict(payload)

    expected_type = _slicer_profile_json_type(kind)
    if expected_type:
        normalized["type"] = expected_type

    from_value = normalized.get("from")
    if isinstance(from_value, str) and from_value.strip():
        normalized["from"] = from_value.strip().lower()
    elif expected_type:
        normalized["from"] = "user"

    if expected_type == "process":
        process_compatible = _string_values_from_any(normalized.get("compatible_printers"))
        uploaded_machine_names = _uploaded_machine_profile_names()
        if uploaded_machine_names:
            merged = _dedupe_preserve_order([*process_compatible, *uploaded_machine_names])
            if merged:
                normalized["compatible_printers"] = merged

    return (json.dumps(normalized, ensure_ascii=False, indent=4) + "\n").encode("utf-8")


def _normalize_existing_uploaded_profile_json_files() -> None:
    for kind, profile_dir in (
        ("machine", SLICER_PROFILE_PRINTER_DIR),
        ("process", SLICER_PROFILE_PRINT_SETTINGS_DIR),
        ("filament", SLICER_PROFILE_FILAMENT_DIR),
    ):
        for profile_path in _list_slicer_profile_files(profile_dir, {".json"}):
            temp_path = profile_path.with_suffix(f"{profile_path.suffix}.tmp")
            try:
                text = profile_path.read_text(encoding="utf-8-sig", errors="ignore")
                payload = json.loads(text)
                if not isinstance(payload, dict):
                    continue

                normalized_bytes = _normalize_uploaded_profile_json_bytes(payload, kind)
                try:
                    current_bytes = profile_path.read_bytes()
                    if current_bytes == normalized_bytes:
                        continue
                except Exception:
                    pass

                with temp_path.open("wb") as fh:
                    fh.write(normalized_bytes)
                temp_path.replace(profile_path)
            except Exception:
                try:
                    temp_path.unlink(missing_ok=True)
                except Exception:
                    pass


def _json_profile_filename_from_payload_name(payload_name: str) -> str:
    raw = str(payload_name or "").strip()
    if not raw:
        return ""
    parsed = Path(raw)
    base = str(parsed.stem or raw).strip() if parsed.suffix.lower() == ".json" else raw
    if not base:
        return ""
    name = sanitize_filename(f"{base}.json")
    if str(Path(name).suffix or "").lower() != ".json":
        name = sanitize_filename(f"{Path(name).stem}.json")
    return name


def _dedupe_filename_for_request(filename: str, used_names: set[str]) -> str:
    ext = str(Path(filename).suffix or "")
    if not ext:
        ext = ".json"
    base = str(Path(filename).stem or f"profil-{secrets.token_hex(3)}").strip() or f"profil-{secrets.token_hex(3)}"
    candidate = sanitize_filename(f"{base}{ext}")
    idx = 2
    while candidate.lower() in used_names:
        candidate = sanitize_filename(f"{base}-{idx}{ext}")
        idx += 1
    used_names.add(candidate.lower())
    return candidate


def _list_slicer_profile_files(profile_dir: Path, allowed_exts: Optional[set[str]] = None) -> list[Path]:
    try:
        files = [p for p in profile_dir.iterdir() if p.is_file()]
    except Exception:
        return []

    out: list[Path] = []
    for path in files:
        ext = str(path.suffix or "").lower()
        if allowed_exts and ext not in allowed_exts:
            continue
        out.append(path)

    out.sort(key=lambda p: p.name.lower())
    return out


def _latest_slicer_profile_file(paths: Iterable[Path]) -> Optional[Path]:
    latest_path: Optional[Path] = None
    latest_mtime = float("-inf")
    for path in paths:
        try:
            mtime = float(path.stat().st_mtime)
        except Exception:
            continue
        if mtime > latest_mtime:
            latest_mtime = mtime
            latest_path = path
    return latest_path


def _effective_bambustudio_config_path() -> str:
    configured = str(BAMBUSTUDIO_CONFIG_PATH or "").strip()
    if configured:
        return configured
    latest_config = _latest_slicer_profile_file(
        _list_slicer_profile_files(SLICER_PROFILE_CONFIG_DIR, SLICER_PROFILE_ALLOWED_CONFIG_EXTS)
    )
    return str(latest_config) if latest_config else ""


def _effective_bambustudio_load_settings() -> str:
    configured = str(BAMBUSTUDIO_LOAD_SETTINGS or "").strip()
    if configured:
        return configured
    return ""


def _effective_bambustudio_load_filaments() -> str:
    configured = str(BAMBUSTUDIO_LOAD_FILAMENTS or "").strip()
    if configured:
        return configured
    return ""


def _slicer_profile_meta(profile_dir: Path, allowed_exts: Optional[set[str]] = None) -> dict[str, Any]:
    files = _list_slicer_profile_files(profile_dir, allowed_exts)
    total_size = 0
    updated_at = ""
    latest_file = _latest_slicer_profile_file(files)
    if latest_file is not None:
        try:
            stat = latest_file.stat()
            updated_at = datetime.fromtimestamp(stat.st_mtime, timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        except Exception:
            updated_at = ""

    file_items: list[dict[str, Any]] = []
    for file_path in files:
        file_size = 0
        file_updated = ""
        try:
            stat = file_path.stat()
            file_size = max(0, int(stat.st_size))
            file_updated = datetime.fromtimestamp(stat.st_mtime, timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        except Exception:
            file_size = 0
            file_updated = ""

        total_size += file_size
        if len(file_items) < 25:
            file_items.append(
                {
                    "name": file_path.name,
                    "path": str(file_path),
                    "size": file_size,
                    "updated_at": file_updated,
                }
            )

    return {
        "path": str(profile_dir),
        "exists": bool(files),
        "size": total_size,
        "updated_at": updated_at,
        "count": len(files),
        "omitted": max(0, len(files) - len(file_items)),
        "files": file_items,
    }


def _migrate_legacy_slicer_profile_files() -> None:
    legacy_mappings = (
        (SLICER_PROFILE_LEGACY_MACHINE_PATH, SLICER_PROFILE_MACHINE_PATH),
        (SLICER_PROFILE_LEGACY_PROCESS_PATH, SLICER_PROFILE_PROCESS_PATH),
        (SLICER_PROFILE_LEGACY_FILAMENT_PATH, SLICER_PROFILE_FILAMENT_PATH),
        (SLICER_PROFILE_LEGACY_CONFIG_PATH, SLICER_PROFILE_CONFIG_PATH),
    )
    for legacy_path, target_path in legacy_mappings:
        if not legacy_path.exists() or not legacy_path.is_file():
            continue
        if target_path.exists() and target_path.is_file():
            continue
        try:
            target_path.parent.mkdir(parents=True, exist_ok=True)
            legacy_path.replace(target_path)
        except Exception:
            continue


def _ensure_storage_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    BAMBU_DIR.mkdir(parents=True, exist_ok=True)
    UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)
    TUS_TMP_DIR.mkdir(parents=True, exist_ok=True)
    THUMBS_DIR.mkdir(parents=True, exist_ok=True)
    FILE_ATTACHMENTS_DIR.mkdir(parents=True, exist_ok=True)
    PRINT_READY_PROJECT_UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    SLICER_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    BAMBU_SLICED_DIR.mkdir(parents=True, exist_ok=True)
    BAMBU_EFFECTIVE_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    SLICER_PROFILE_PRINTER_DIR.mkdir(parents=True, exist_ok=True)
    SLICER_PROFILE_PRINT_SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
    SLICER_PROFILE_FILAMENT_DIR.mkdir(parents=True, exist_ok=True)
    SLICER_PROFILE_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    _migrate_legacy_slicer_profile_files()
    _normalize_existing_uploaded_profile_json_files()


def _install_state_exists() -> bool:
    return INSTALL_STATE_PATH.exists()


def _mark_install_initialized(reason: str = "unknown") -> None:
    if _install_state_exists():
        return
    with INSTALL_STATE_LOCK:
        if _install_state_exists():
            return
        payload = {
            "app": "fjord3d",
            "initialized": True,
            "initialized_at": now_iso(),
            "reason": str(reason or "unknown"),
            "db_path": str(DB_PATH),
        }
        INSTALL_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = INSTALL_STATE_PATH.with_name(f".{INSTALL_STATE_PATH.name}.{os.getpid()}.tmp")
        tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_path, INSTALL_STATE_PATH)


def _ensure_install_state_for_existing_users() -> None:
    try:
        if users_count() > 0:
            _mark_install_initialized("existing-users")
    except Exception:
        pass


def _setup_locked_response():
    message = "Fjord3D er allerede initialiseret, men databasen mangler eller er tom."
    if request.path.startswith("/api/"):
        return jsonify(
            {
                "ok": False,
                "error": message,
                "recovery_required": True,
            }
        ), 503
    return render_template(
        "setup_locked.html",
        app_name="Fjord3D",
        db_path=str(DB_PATH),
    ), 503


def _run_startup_preflight() -> None:
    attempts = STARTUP_RETRY_ATTEMPTS
    delay_sec = STARTUP_RETRY_DELAY_SEC
    for attempt in range(1, attempts + 1):
        try:
            _ensure_storage_dirs()
            init_db()
            _ensure_install_state_for_existing_users()
            migrate_thumbnail_render_style_if_needed()
            if attempt > 1:
                print(
                    f"[startup] storage/db became available on attempt {attempt}/{attempts}.",
                    flush=True,
                )
            return
        except Exception as exc:
            print(
                f"[startup] preflight attempt {attempt}/{attempts} failed: {exc}",
                flush=True,
            )
            if attempt >= attempts:
                raise
            time.sleep(delay_sec)


def _load_or_create_secret() -> str:
    env_secret = os.getenv("APP_SECRET", "").strip()
    if env_secret:
        return env_secret

    secret_path = DATA_DIR / "secret_key.txt"
    if secret_path.exists():
        try:
            value = secret_path.read_text(encoding="utf-8").strip()
            if value:
                return value
        except Exception:
            pass

    value = secrets.token_urlsafe(48)
    secret_path.write_text(value, encoding="utf-8")
    return value


def _is_relative_to(base: Path, candidate: Path) -> bool:
    base_r = base.resolve()
    cand_r = candidate.resolve()
    try:
        return cand_r.is_relative_to(base_r)
    except AttributeError:
        return str(cand_r).lower().startswith(str(base_r).lower())


def normalize_username(raw: str) -> str:
    value = str(raw or "").strip()
    if len(value) < 2 or len(value) > 40:
        raise ValueError("Brugernavn skal være mellem 2 og 40 tegn.")
    if "@" in value:
        raise ValueError("En mailadresse er ikke gyldig i feltet Brugernavn.")
    if re.search(r"[\\/:*?\"<>|\s]", value):
        raise ValueError("Brugernavn må ikke indeholde mellemrum eller specialtegn som / \\ : * ?")
    return value


def normalize_person_name(raw: str, label: str = "Navn", required: bool = True, forbid_email: bool = False) -> str:
    value = re.sub(r"\s+", " ", str(raw or "").strip())
    if not value:
        if required:
            raise ValueError(f"{label} er påkrævet.")
        return ""
    if forbid_email and "@" in value:
        raise ValueError(f"En mailadresse er ikke gyldig i feltet {label}.")
    if len(value) > 80:
        raise ValueError(f"{label} må højst være 80 tegn.")
    if any(ord(ch) < 32 or ch in {"\x00", "/", "\\", ":", "*", "?", "\"", "<", ">", "|"} for ch in value):
        raise ValueError(f"{label} indeholder ugyldige tegn.")
    return value


def last_name_to_initial(raw: str, required: bool = True, forbid_email: bool = False) -> str:
    value = normalize_person_name(raw, "Efternavn", required=required, forbid_email=forbid_email)
    if not value:
        return ""
    for ch in value:
        if ch.isalpha():
            return ch.upper()[0]
    raise ValueError("Efternavn skal indeholde mindst et bogstav.")


def normalize_last_initial(raw: str, required: bool = True) -> str:
    value = str(raw or "").strip()
    if not value:
        if required:
            raise ValueError("Efternavn skal indeholde mindst et bogstav.")
        return ""
    for ch in value:
        if ch.isalpha():
            return ch.upper()[0]
    raise ValueError("Efternavn skal indeholde mindst et bogstav.")


def normalize_user_language(value: Any, default: str = DEFAULT_USER_LANGUAGE) -> str:
    lang = str(value or "").strip().lower()
    if lang in USER_LANGUAGE_CODES:
        return lang
    default_lang = str(default or DEFAULT_USER_LANGUAGE).strip().lower()
    if default_lang in USER_LANGUAGE_CODES:
        return default_lang
    return DEFAULT_USER_LANGUAGE


def user_language_label(value: Any) -> str:
    lang = normalize_user_language(value)
    labels = {code: label for code, label in USER_LANGUAGE_OPTIONS}
    return labels.get(lang, lang.upper())


def user_display_name(first_name: str, last_initial: str, fallback: str = "") -> str:
    name = normalize_person_name(first_name, "Navn", required=False)
    initial = str(last_initial or "").strip().upper()[:1]
    if name and initial:
        return f"{name} {initial}."
    if name:
        return name
    return str(fallback or "").strip()


def normalize_folder_path(raw: str) -> str:
    text = str(raw or "").replace("\\", "/").strip()
    while "//" in text:
        text = text.replace("//", "/")
    text = text.strip("/")
    if not text:
        return ""
    segments: list[str] = []
    for segment in text.split("/"):
        seg = segment.strip()
        if not seg:
            continue
        if seg in {".", ".."}:
            raise ValueError("Ugyldig mappe")
        if len(seg) > 120:
            raise ValueError("Mappenavn er for langt")
        if "\x00" in seg:
            raise ValueError("Ugyldig mappe")
        segments.append(seg)
    return "/".join(segments)


def folder_allows_upload_target(folder_path: str, allow_users_subfolders: bool = False) -> bool:
    folder = normalize_folder_path(folder_path)
    if not folder:
        return False
    parts = [part for part in folder.split("/") if part]
    if parts and parts[0].lower() == "users":
        if len(parts) == 1:
            return False
        if allow_users_subfolders:
            return True
        return len(parts) >= 3 and bool(DATE_FOLDER_RE.match(parts[2]))
    return True


def _plain_text_from_html(raw: Any, max_len: int = 4000) -> str:
    text = str(raw or "")
    if not text:
        return ""
    text = re.sub(r"(?i)<\s*br\s*/?\s*>", "\n", text)
    text = re.sub(r"(?i)</\s*p\s*>", "\n", text)
    text = re.sub(r"(?i)</\s*li\s*>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    text = "\n".join(line for line in lines if line)
    return text[:max_len].strip()


def _unique_strings(values: Iterable[Any], limit: int = 20) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
        if len(out) >= limit:
            break
    return out


def folder_abs_path(folder_path: str) -> Tuple[str, Path]:
    normalized = normalize_folder_path(folder_path)
    absolute = (UPLOAD_ROOT / normalized).resolve() if normalized else UPLOAD_ROOT.resolve()
    if not _is_relative_to(UPLOAD_ROOT, absolute):
        raise ValueError("Ugyldig mappe")
    return normalized, absolute


def sanitize_filename(raw_name: str) -> str:
    source = Path(str(raw_name or "")).name
    # Keep Unicode letters (including æøå) while removing unsafe/control chars.
    cleaned_chars: list[str] = []
    for ch in source:
        if ch in {"/", "\\", "\x00"}:
            continue
        if ord(ch) < 32:
            continue
        cleaned_chars.append(ch)

    clean = "".join(cleaned_chars).strip()
    clean = re.sub(r"\s+", " ", clean)
    clean = clean.strip(". ")
    if not clean:
        clean = f"upload-{secrets.token_hex(4)}"
    if len(clean) > 240:
        stem = Path(clean).stem[:200]
        ext = Path(clean).suffix[:20]
        clean = f"{stem}{ext}"
    return clean


def token_digest(token: str) -> str:
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


def permission_allows(actual: str, needed: str) -> bool:
    return PERMISSION_RANK.get(str(actual or ""), 0) >= PERMISSION_RANK.get(str(needed or ""), 0)


def guess_mime(filename: str, ext: str) -> str:
    ext_l = str(ext or "").lower()
    if ext_l == ".glb":
        return "model/gltf-binary"
    if ext_l == ".gltf":
        return "model/gltf+json"
    if ext_l == ".stl":
        return "model/stl"
    if ext_l == ".3mf":
        return "application/vnd.ms-package.3dmanufacturing-3dmodel+xml"
    if ext_l in {".lys", ".lyt", ".pwscene"}:
        return "application/octet-stream"
    if ext_l == ".obj":
        return "model/obj"
    guessed, _ = mimetypes.guess_type(filename)
    return guessed or "application/octet-stream"


def _is_allowed_primary_3d_upload(filename: str) -> bool:
    ext = str(Path(str(filename or "")).suffix or "").lower()
    return ext in PRIMARY_3D_UPLOAD_ALLOWED_EXTS


def _is_allowed_primary_3d_model_upload(filename: str) -> bool:
    ext = str(Path(str(filename or "")).suffix or "").lower()
    return ext in PRIMARY_3D_MODEL_UPLOAD_ALLOWED_EXTS


def _unsupported_primary_3d_upload_error(filename: str) -> str:
    name = str(filename or "Filen").strip() or "Filen"
    return f"{name} understøttes ikke. Upload kun {PRIMARY_3D_UPLOAD_ALLOWED_LABEL} filer."


def _is_allowed_print_ready_project_file(filename: str) -> bool:
    ext = str(Path(str(filename or "")).suffix or "").lower()
    return ext in PRINT_READY_PROJECT_FILE_ALLOWED_EXTS


def _unsupported_print_ready_project_file_error(filename: str) -> str:
    name = str(filename or "Filen").strip() or "Filen"
    return f"{name} understøttes ikke. Upload kun {PRINT_READY_PROJECT_FILE_ALLOWED_LABEL} filer."


def rejected_file_ext(filename: str) -> str:
    ext = str(Path(str(filename or "")).suffix or "").strip().lower()
    return ext or "(ingen)"


def log_rejected_file_type(
    filename: str,
    reason: str,
    context: str = "upload",
    actor: str = "",
    folder_path: str = "",
    source: str = "server",
) -> None:
    name = sanitize_filename(str(filename or "Ukendt fil"))
    ext = rejected_file_ext(filename)
    safe_reason = str(reason or "Filtypen er ikke tilladt").strip()[:500]
    safe_context = str(context or "upload").strip().lower()[:80] or "upload"
    safe_actor = str(actor or "").strip()[:120]
    safe_source = str(source or "server").strip().lower()[:40] or "server"
    try:
        safe_folder = normalize_folder_path(str(folder_path or ""))
    except Exception:
        safe_folder = ""
    try:
        with closing(get_conn()) as conn:
            conn.execute(
                """
                INSERT INTO rejected_file_types(
                    ext, filename, context, reason, folder_path, actor, source, created_at
                ) VALUES(?,?,?,?,?,?,?,?)
                """,
                (
                    ext[:40],
                    name[:240],
                    safe_context,
                    safe_reason,
                    safe_folder,
                    safe_actor,
                    safe_source,
                    now_iso(),
                ),
            )
            conn.commit()
    except Exception:
        pass


def parse_iso_or_none(raw: Any) -> Optional[datetime]:
    value = str(raw or "").strip()
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except Exception:
        return None


def expiry_from_payload(payload: dict) -> Optional[str]:
    try:
        value = int(str(payload.get("expires_value", "7") or "7").strip())
    except Exception:
        value = 7
    unit = str(payload.get("expires_unit") or "days").strip().lower()
    if value <= 0:
        return None
    if unit == "hours":
        dt = datetime.now(timezone.utc) + timedelta(hours=value)
    else:
        dt = datetime.now(timezone.utc) + timedelta(days=value)
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def share_is_expired(expires_at: Any) -> bool:
    dt = parse_iso_or_none(expires_at)
    if dt is None:
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt < datetime.now(timezone.utc)


def upload_relative_path(folder_path: str, filename: str) -> str:
    folder = normalize_folder_path(folder_path)
    return f"{folder}/{filename}" if folder else filename


def username_to_folder_slug(username: str, user_id: Optional[int] = None) -> str:
    normalized = str(username or "").strip().lower()
    chars: list[str] = []
    for ch in normalized:
        if ch in {"/", "\\", ":", "*", "?", "\"", "<", ">", "|", "\x00"}:
            continue
        if ch.isspace():
            chars.append("-")
            continue
        if ord(ch) < 32:
            continue
        chars.append(ch)
    slug = "".join(chars)
    slug = re.sub(r"-{2,}", "-", slug).strip("-._ ")
    if not slug:
        slug = f"user-{int(user_id or 0)}" if user_id else "user"
    return slug


def sanitize_folder_segment(raw: str, fallback: str = "user") -> str:
    value = re.sub(r"\s+", " ", str(raw or "").strip())
    chars: list[str] = []
    for ch in value:
        if ch in {"/", "\\", ":", "*", "?", "\"", "<", ">", "|", "\x00"}:
            continue
        if ord(ch) < 32:
            continue
        chars.append(ch)
    segment = "".join(chars).strip(". ")
    if len(segment) > 120:
        segment = segment[:120].rstrip(". ")
    return segment or fallback


def user_profile_folder_segment(
    username: str,
    first_name: str = "",
    last_initial: str = "",
    user_id: Optional[int] = None,
) -> str:
    fallback = username_to_folder_slug(username, user_id)
    clean_username = sanitize_folder_segment(str(username or "").strip(), fallback=fallback)
    clean_first_name = normalize_person_name(first_name, "Navn", required=False)
    clean_last_initial = normalize_last_initial(last_initial, required=False)
    if clean_first_name and clean_last_initial:
        return sanitize_folder_segment(f"{clean_username} ({clean_first_name} {clean_last_initial})", fallback=fallback)
    if clean_first_name:
        return sanitize_folder_segment(f"{clean_username} ({clean_first_name})", fallback=fallback)
    return clean_username


def _ancestor_paths(path: str) -> list[str]:
    folder = normalize_folder_path(path)
    if not folder:
        return []
    parts = folder.split("/")
    out: list[str] = []
    for i in range(1, len(parts)):
        out.append("/".join(parts[:i]))
    return out


def _is_print_ready_project_files_folder_path(path: str) -> bool:
    folder = normalize_folder_path(path)
    if not folder:
        return False
    target = PRINT_READY_PROJECT_FILES_FOLDER_NAME.lower()
    return any(part.lower() == target for part in folder.split("/"))


def _folder_clauses(prefixes: Iterable[str]) -> Tuple[str, list[str]]:
    parts: list[str] = []
    params: list[str] = []
    for prefix in prefixes:
        p = normalize_folder_path(prefix)
        if not p:
            continue
        parts.append("(folder_path = ? OR folder_path LIKE ?)")
        params.append(p)
        params.append(f"{p}/%")
    if not parts:
        return "1=0", []
    return " OR ".join(parts), params


def _collapse_folder_prefixes(paths: Iterable[str]) -> list[str]:
    normalized: list[str] = []
    for raw in paths:
        try:
            p = normalize_folder_path(str(raw or ""))
        except Exception:
            continue
        if p:
            normalized.append(p)
    unique_sorted = sorted(set(normalized), key=lambda x: (len(x), x.lower()))
    out: list[str] = []
    for p in unique_sorted:
        if any(p == kept or p.startswith(kept + "/") for kept in out):
            continue
        out.append(p)
    return out


def _thumbnail_rel_name(file_id: int) -> str:
    return f"{int(file_id)}.png"


def _thumbnail_abs_path_from_rel(rel_name: str) -> Path:
    rel = str(rel_name or "").strip()
    if not rel:
        raise ValueError("Missing thumbnail path")
    safe = Path(rel).name
    out = (THUMBS_DIR / safe).resolve()
    if not _is_relative_to(THUMBS_DIR, out):
        raise ValueError("Invalid thumbnail path")
    return out


def _safe_remove_thumbnail(rel_name: str) -> None:
    rel = str(rel_name or "").strip()
    if not rel:
        return
    try:
        thumb_path = _thumbnail_abs_path_from_rel(rel)
        if thumb_path.exists() and thumb_path.is_file():
            thumb_path.unlink(missing_ok=True)
    except Exception:
        pass


def _attachment_abs_path_from_rel(rel_name: str) -> Path:
    rel = str(rel_name or "").replace("\\", "/").strip().strip("/")
    if not rel:
        raise ValueError("Missing attachment path")
    out = (FILE_ATTACHMENTS_DIR / rel).resolve()
    if not _is_relative_to(FILE_ATTACHMENTS_DIR, out):
        raise ValueError("Invalid attachment path")
    return out


def _safe_remove_attachment(rel_name: str) -> None:
    rel = str(rel_name or "").strip()
    if not rel:
        return
    try:
        path = _attachment_abs_path_from_rel(rel)
        if path.exists() and path.is_file():
            path.unlink(missing_ok=True)
    except Exception:
        pass


def _print_ready_project_upload_abs_path_from_rel(rel_name: str) -> Path:
    rel = str(rel_name or "").replace("\\", "/").strip().strip("/")
    if not rel:
        raise ValueError("Missing project file path")
    out = (PRINT_READY_PROJECT_UPLOADS_DIR / rel).resolve()
    if not _is_relative_to(PRINT_READY_PROJECT_UPLOADS_DIR, out):
        raise ValueError("Invalid project file path")
    return out


def _safe_remove_print_ready_project_upload(rel_name: str) -> None:
    rel = str(rel_name or "").strip()
    if not rel:
        return
    try:
        path = _print_ready_project_upload_abs_path_from_rel(rel)
        if path.exists() and path.is_file():
            path.unlink(missing_ok=True)
    except Exception:
        pass


def _attachment_ext_from_upload(filename: str, mime_type: str) -> str:
    ext = str(Path(filename or "").suffix or "").lower()
    if ext in FILE_ATTACHMENT_ALLOWED_EXTS:
        return ext
    mapped = FILE_ATTACHMENT_MIME_TO_EXT.get(str(mime_type or "").strip().lower(), "")
    return mapped if mapped in FILE_ATTACHMENT_ALLOWED_EXTS else ""


def _attachment_is_heic_upload(filename: str, mime_type: str) -> bool:
    ext = str(Path(filename or "").suffix or "").lower()
    if ext in FILE_ATTACHMENT_HEIC_EXTS:
        return True
    return str(mime_type or "").strip().lower() in FILE_ATTACHMENT_HEIC_MIME_TYPES


def _attachment_save_heic_as_jpg(upload: Any, abs_path: Path) -> bool:
    if not HEIC_CONVERSION_AVAILABLE:
        return False
    try:
        stream = getattr(upload, "stream", None)
        if stream is None:
            return False
        stream.seek(0)
        with Image.open(stream) as src_img:
            img = ImageOps.exif_transpose(src_img)
            if img.mode not in {"RGB", "L"}:
                img = img.convert("RGB")
            elif img.mode == "L":
                img = img.convert("RGB")
            img.save(abs_path, format="JPEG", quality=92, optimize=True)
        return True
    except Exception:
        return False


def _attachment_size_from_filestorage(file_storage: Any) -> int:
    stream = getattr(file_storage, "stream", None)
    if stream is None:
        return -1
    try:
        pos = stream.tell()
        stream.seek(0, os.SEEK_END)
        size = int(stream.tell())
        stream.seek(pos, os.SEEK_SET)
        return max(0, size)
    except Exception:
        return -1


def _cleanup_file_attachments_for_file(file_id: int) -> None:
    file_id_i = int(file_id)
    rels: list[str] = []
    with closing(get_conn()) as conn:
        rows = conn.execute(
            "SELECT rel_name FROM file_attachments WHERE file_id=?",
            (file_id_i,),
        ).fetchall()
    for row in rows:
        rel = str(row["rel_name"] or "").strip()
        if rel:
            rels.append(rel)
    for rel in rels:
        _safe_remove_attachment(rel)


def _zip_member_parts(member_name: str) -> list[str]:
    raw = str(member_name or "").replace("\\", "/").strip()
    raw = raw.lstrip("/")
    if not raw:
        return []
    parts = [p for p in raw.split("/") if p not in {"", "."}]
    if any(p == ".." for p in parts):
        return []
    return parts


def _zip_info_is_symlink(info: zipfile.ZipInfo) -> bool:
    try:
        mode = (int(info.external_attr) >> 16) & 0o170000
        return mode == 0o120000
    except Exception:
        return False


def _zip_entry_is_ignored(parts: list[str]) -> bool:
    if not parts:
        return True
    joined = "/".join(parts)
    return joined.startswith("__MACOSX/") or parts[-1] in {".DS_Store", "Thumbs.db"}


def _zip_member_safety_issue(member_name: str) -> str:
    raw = str(member_name or "")
    if not raw.strip():
        return "tomt filnavn"
    if "\x00" in raw or any(ord(ch) < 32 for ch in raw):
        return "indeholder kontroltegn"

    normalized = raw.replace("\\", "/").strip()
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        return "absolut sti"

    parts = [p for p in normalized.split("/") if p not in {"", "."}]
    if not parts:
        return "tomt filnavn"
    if any(part == ".." for part in parts):
        return "forsøger at skrive uden for mål-mappen"
    if any(len(part.strip()) > 240 for part in parts):
        return "har for langt filnavn"
    return ""


def _zip_scan_error_message(errors: list[str]) -> str:
    if not errors:
        return "ZIP blev afvist før udpakning."
    preview = "; ".join(errors[:6])
    extra = f" (+{len(errors) - 6} flere)" if len(errors) > 6 else ""
    return f"ZIP blev afvist før udpakning: {preview}{extra}"


def validate_zip_upload_contents(
    zip_path: Path,
    original_zip_name: str = "",
    log_rejections: bool = False,
    actor: str = "",
    folder_path: str = "",
    context: str = "zip",
) -> dict[str, int]:
    _ = original_zip_name
    errors: list[str] = []
    allowed_count = 0
    total_uncompressed = 0

    try:
        with zipfile.ZipFile(zip_path, "r") as archive:
            infos = archive.infolist()
            if len(infos) > ZIP_UPLOAD_MAX_FILES:
                errors.append(f"for mange elementer (maks {ZIP_UPLOAD_MAX_FILES})")

            for info in infos:
                raw_name = str(info.filename or "")
                issue = _zip_member_safety_issue(raw_name)
                parts = _zip_member_parts(raw_name)
                if issue:
                    errors.append(f"{raw_name or 'ukendt'}: {issue}")
                    continue
                if _zip_entry_is_ignored(parts):
                    continue

                if not info.is_dir():
                    file_name = sanitize_filename(parts[-1])
                    if not file_name or not _is_allowed_primary_3d_model_upload(file_name):
                        reason = f"Filtypen er ikke tilladt i ZIP ({PRIMARY_3D_MODEL_UPLOAD_ALLOWED_LABEL})"
                        errors.append(f"{raw_name}: {reason}")
                        if log_rejections:
                            log_rejected_file_type(raw_name, reason, context=context, actor=actor, folder_path=folder_path, source="zip")
                        continue

                if int(info.flag_bits or 0) & 0x1:
                    errors.append(f"{raw_name}: krypterede ZIP-filer er ikke tilladt")
                    continue
                if _zip_info_is_symlink(info):
                    errors.append(f"{raw_name}: symlinks er ikke tilladt")
                    continue
                if info.compress_type not in ZIP_UPLOAD_ALLOWED_COMPRESSION_METHODS:
                    errors.append(f"{raw_name}: ukendt ZIP-komprimering")
                    continue

                try:
                    file_size = max(0, int(info.file_size or 0))
                except Exception:
                    file_size = 0
                total_uncompressed += file_size
                if total_uncompressed > ZIP_UPLOAD_MAX_UNCOMPRESSED_BYTES:
                    errors.append("ZIP er for stor efter udpakning")
                    break

                try:
                    compressed_size = max(0, int(info.compress_size or 0))
                except Exception:
                    compressed_size = 0
                if (
                    ZIP_UPLOAD_MAX_COMPRESSION_RATIO > 0
                    and compressed_size > 0
                    and file_size > 10 * 1024 * 1024
                    and (file_size / compressed_size) > ZIP_UPLOAD_MAX_COMPRESSION_RATIO
                ):
                    errors.append(f"{raw_name}: mistænkelig høj komprimeringsrate")
                    continue

                if info.is_dir():
                    continue

                allowed_count += 1
    except zipfile.BadZipFile:
        raise ValueError("ZIP kunne ikke læses eller er beskadiget")
    except zipfile.LargeZipFile:
        raise ValueError("ZIP kræver Zip64 og kunne ikke valideres")

    if errors:
        raise ValueError(_zip_scan_error_message(errors))
    if allowed_count <= 0:
        raise ValueError(f"ZIP indeholder ingen gyldige 3D-filer ({PRIMARY_3D_MODEL_UPLOAD_ALLOWED_LABEL})")

    return {
        "files": allowed_count,
        "entries": allowed_count,
        "uncompressed_bytes": int(total_uncompressed),
    }


def _extract_zip_upload(
    zip_path: Path,
    base_folder: str,
    uploaded_by: str,
    upload_client_id: Optional[str],
    last_modified_ms: int = 0,
    original_zip_name: str = "",
) -> Tuple[int, Optional[sqlite3.Row], list[str]]:
    _ = upload_client_id
    validate_zip_upload_contents(zip_path, original_zip_name)

    base = normalize_folder_path(base_folder)
    if not base:
        raise ValueError("ZIP kræver en målmappe")

    _, base_abs = folder_abs_path(base)
    base_abs.mkdir(parents=True, exist_ok=True)
    ensure_folder_record(base)

    zip_name_source = str(original_zip_name or zip_path.name or "")
    zip_folder_base = sanitize_folder_segment(Path(zip_name_source).stem, fallback="zip-upload")
    zip_extract_root = normalize_folder_path(f"{base}/{zip_folder_base}") if base else zip_folder_base
    _, zip_extract_root_abs = folder_abs_path(zip_extract_root)
    suffix_idx = 1
    while zip_extract_root_abs.exists():
        zip_folder_candidate = sanitize_folder_segment(
            f"{zip_folder_base}_{suffix_idx}",
            fallback=f"{zip_folder_base}_{suffix_idx}",
        )
        zip_extract_root = normalize_folder_path(f"{base}/{zip_folder_candidate}") if base else zip_folder_candidate
        _, zip_extract_root_abs = folder_abs_path(zip_extract_root)
        suffix_idx += 1

    zip_extract_root_abs.mkdir(parents=True, exist_ok=True)
    ensure_folder_record(zip_extract_root)

    extracted = 0
    first_row: Optional[sqlite3.Row] = None
    created_folders: set[str] = {zip_extract_root}

    def _zip_name_key(raw: str) -> str:
        value = str(raw or "").strip().lower().replace("\\", "/")
        if "/" in value:
            value = value.split("/")[-1]
        if value.endswith(".zip"):
            value = value[:-4]
        value = value.replace("_", "-").replace(" ", "-")
        value = re.sub(r"-+", "-", value)
        return value.strip("-._ ")

    with zipfile.ZipFile(zip_path, "r") as archive:
        infos = archive.infolist()
        if len(infos) > ZIP_UPLOAD_MAX_FILES:
            raise ValueError(f"ZIP indeholder for mange elementer (maks {ZIP_UPLOAD_MAX_FILES})")

        wrapper_prefix = ""
        zip_key = _zip_name_key(zip_name_source)
        if zip_key:
            first_parts: set[str] = set()
            has_root_files = False
            for info in infos:
                if info.is_dir() or _zip_info_is_symlink(info):
                    continue
                parts = _zip_member_parts(info.filename)
                if not parts:
                    continue
                if _zip_entry_is_ignored(parts):
                    continue
                if len(parts) <= 1:
                    has_root_files = True
                    break
                first_parts.add(parts[0])
                if len(first_parts) > 1:
                    break

            if not has_root_files and len(first_parts) == 1:
                candidate = next(iter(first_parts))
                if _zip_name_key(candidate) == zip_key:
                    wrapper_prefix = candidate

        total_uncompressed = 0
        for info in infos:
            if _zip_info_is_symlink(info):
                continue
            try:
                total_uncompressed += int(info.file_size or 0)
            except Exception:
                pass
            if total_uncompressed > ZIP_UPLOAD_MAX_UNCOMPRESSED_BYTES:
                raise ValueError("ZIP er for stor efter udpakning")

            parts = _zip_member_parts(info.filename)
            if not parts:
                continue

            # Ignore common OS metadata folders/files in ZIP archives.
            if _zip_entry_is_ignored(parts):
                continue

            if wrapper_prefix and parts[0] == wrapper_prefix:
                parts = parts[1:]
                if not parts:
                    continue

            if info.is_dir():
                try:
                    inner_dir = normalize_folder_path("/".join(parts))
                    target_folder = normalize_folder_path(f"{zip_extract_root}/{inner_dir}") if inner_dir else zip_extract_root
                except ValueError:
                    continue
                if target_folder and target_folder not in created_folders:
                    _, target_abs = folder_abs_path(target_folder)
                    target_abs.mkdir(parents=True, exist_ok=True)
                    ensure_folder_record(target_folder)
                    created_folders.add(target_folder)
                continue

            file_name = sanitize_filename(parts[-1])
            if not file_name:
                continue
            if not _is_allowed_primary_3d_model_upload(file_name):
                continue

            try:
                inner_dir = normalize_folder_path("/".join(parts[:-1])) if len(parts) > 1 else ""
                target_folder = normalize_folder_path(f"{zip_extract_root}/{inner_dir}") if inner_dir else zip_extract_root
            except ValueError:
                continue
            _, target_abs = folder_abs_path(target_folder)
            target_abs.mkdir(parents=True, exist_ok=True)
            if target_folder and target_folder not in created_folders:
                ensure_folder_record(target_folder)
                created_folders.add(target_folder)

            target_path = allocate_unique_target(target_abs, file_name)
            with archive.open(info, "r") as src, target_path.open("wb") as dst:
                shutil.copyfileobj(src, dst)

            if last_modified_ms > 0:
                try:
                    ts = float(last_modified_ms) / 1000.0
                    os.utime(target_path, (ts, ts))
                except Exception:
                    pass

            row = upsert_file_record(
                folder_path=target_folder,
                filename=target_path.name,
                disk_path=target_path,
                uploaded_by=uploaded_by,
                upload_client_id=None,
            )
            try:
                ext = str(row["ext"] or "").lower()
                if _supports_thumbnail_for_ext(ext):
                    enqueue_thumbnail(int(row["id"]))
            except Exception:
                pass

            if first_row is None:
                first_row = row
            extracted += 1

    return extracted, first_row, sorted(created_folders)


def _set_file_thumbnail_state(
    file_id: int,
    status: str,
    thumb_rel: Optional[str] = None,
    error: Optional[str] = None,
    actor: str = "system",
) -> None:
    safe_status = str(status or "").strip().lower() or "none"
    safe_rel = str(thumb_rel or "").strip()
    safe_error = str(error or "").strip()
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT folder_path, filename, thumb_status, thumb_error FROM files WHERE id=?",
            (int(file_id),),
        ).fetchone()
        prev_status = str(row["thumb_status"] or "").strip().lower() if row else ""
        prev_error = str(row["thumb_error"] or "").strip() if row else ""

        conn.execute(
            """
            UPDATE files
            SET thumb_status=?,
                thumb_rel=?,
                thumb_error=?,
                thumb_updated_at=?
            WHERE id=?
            """,
            (
                safe_status,
                safe_rel or None,
                safe_error[:1000] or None,
                now_iso(),
                int(file_id),
            ),
        )

        status_changed = prev_status != safe_status
        error_changed = bool(safe_error) and safe_error != prev_error
        if row is not None and (status_changed or error_changed):
            message = {
                "queued": "Thumbnail sat i kø",
                "processing": "Thumbnail generering startet",
                "ready": "Thumbnail klar",
                "cancelled": "Thumbnail annulleret",
                "skipped": safe_error or "Thumbnail sprunget over",
                "none": "Thumbnail ikke relevant for filtypen",
                "error": safe_error or "Thumbnail fejl",
            }.get(safe_status, f"Thumbnail status: {safe_status}")
            level = "error" if safe_status == "error" else ("warn" if safe_status == "skipped" else "info")
            _insert_activity_log_conn(
                conn,
                kind="thumbnail",
                action=safe_status,
                message=message,
                level=level,
                folder_path=str(row["folder_path"] or ""),
                target=str(row["filename"] or ""),
                actor=actor,
                file_id=int(file_id),
            )

        conn.commit()


def _supports_thumbnail_for_ext(ext: str) -> bool:
    return str(ext or "").lower() in THUMBABLE_3D_EXTENSIONS


def _effective_file_ext(ext: str, filename: str = "") -> str:
    raw_ext = str(ext or "").strip().lower()
    if raw_ext and not raw_ext.startswith("."):
        raw_ext = f".{raw_ext}"
    name_ext = str(Path(str(filename or "")).suffix or "").strip().lower()
    if raw_ext and name_ext and raw_ext != name_ext:
        # Prefer filename extension if DB ext is stale/mismatched.
        return name_ext
    return raw_ext or name_ext


def _supports_slicing_for_ext(ext: str) -> bool:
    return str(ext or "").lower() in SLICABLE_3D_EXTENSIONS


def _init_slice_jobs(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS slice_jobs (
            file_id INTEGER NOT NULL UNIQUE REFERENCES files(id) ON DELETE CASCADE,
            job_id TEXT PRIMARY KEY,
            payload TEXT,
            attempts INTEGER NOT NULL DEFAULT 0,
            progress TEXT,
            result_id INTEGER REFERENCES files(id) ON DELETE SET NULL
        )
    """)


def _set_file_slice_state(
    file_id: int,
    status: str,
    error: str = "",
    actor: str = "system",
    *,
    job_id: str,
    payload: Optional[dict] = None,
    result_id: Optional[int] = None,
) -> bool:
    # Serialize job admission, cancellation and the publication claim across workers.
    safe_status = status
    safe_error = str(error or "").strip()
    with closing(get_conn()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT folder_path, filename, slice_status, slice_error, slice_job_id FROM files WHERE id=?",
            (int(file_id),),
        ).fetchone()
        prev_status = str(row["slice_status"] or "").strip().lower() if row else ""
        prev_error = str(row["slice_error"] or "").strip() if row else ""

        if row is None:
            return False
        if status == "queued":
            if prev_status in {"queued", "processing", "publishing"}:
                return False
        elif row["slice_job_id"] != job_id or prev_status not in {
            "processing": {"queued"},
            "publishing": {"processing"},
            "ready": {"publishing"},
            "canceled": {"queued", "processing"},
            "error": {"queued", "processing", "publishing"},
        }[status]:
            return False

        conn.execute(
            "UPDATE files SET slice_status=?, slice_error=?, slice_updated_at=?, slice_job_id=? WHERE id=?",
            (status, safe_error[:1000] or None, now_iso(), job_id, file_id),
        )

        # Commit admission and settings together. Clear private presets and
        # model edits as soon as the job reaches a terminal state.
        if status == "queued":
            conn.execute("INSERT OR REPLACE INTO slice_jobs(file_id, job_id, payload) VALUES (?,?,?)",
                         (file_id, job_id, json.dumps(payload) if payload else None))
        elif status == "processing":
            conn.execute("UPDATE slice_jobs SET attempts=attempts+1, progress=NULL WHERE job_id=?", (job_id,))
        elif status == "ready":
            conn.execute("UPDATE slice_jobs SET payload=NULL, progress=NULL, result_id=? WHERE job_id=?",
                         (result_id, job_id))
        elif status in {"error", "canceled"}:
            conn.execute("DELETE FROM slice_jobs WHERE job_id=?", (job_id,))

        status_changed = prev_status != safe_status
        error_changed = bool(safe_error) and safe_error != prev_error
        if row is not None and (status_changed or error_changed):
            message = {
                "queued": "Slice sat i kø",
                "canceled": "Slicing annulleret",
                "publishing": "Gemmer printfil",
                "processing": "Slicing startet",
                "ready": "Slicing færdig",
                "none": "Slice nulstillet",
                "error": safe_error or "Slicing fejl",
            }.get(safe_status, f"Slice status: {safe_status}")
            _insert_activity_log_conn(
                conn,
                kind="slice",
                action=safe_status,
                message=message,
                level="error" if safe_status == "error" else "info",
                folder_path=str(row["folder_path"] or ""),
                target=str(row["filename"] or ""),
                actor=actor,
                file_id=int(file_id),
            )

        conn.commit()
        return True


def _split_profile_env_list(raw_value: str) -> list[str]:
    out: list[str] = []
    for token in str(raw_value or "").split(","):
        value = str(token or "").strip()
        if value:
            out.append(value)
    return out


def _dedupe_preserve_order(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in values:
        value = str(raw or "").strip()
        if not value:
            continue
        key = value.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(value)
    return out


def _extract_profile_name_from_section(section_name: str, prefixes: tuple[str, ...]) -> str:
    original = str(section_name or "").strip()
    lowered = original.lower()
    if not original:
        return ""
    for prefix in prefixes:
        if lowered.startswith(prefix):
            name = original[len(prefix):].strip()
            if name.startswith(":"):
                name = name[1:].strip()
            return name
    return ""


def _expected_profile_type_for_dir(profile_dir: Path) -> str:
    name = str(profile_dir.name or "").strip().lower()
    if name in {"machine", "process", "filament"}:
        return name
    return ""


def _read_profile_json_payload(profile_file: Path) -> Optional[dict[str, Any]]:
    try:
        text = profile_file.read_text(encoding="utf-8-sig", errors="ignore")
    except Exception:
        return None

    if not text:
        return None

    try:
        payload = json.loads(text)
    except Exception:
        return None

    if not isinstance(payload, dict):
        return None
    return payload


def _profile_json_name_candidates(payload: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for key in (
        "name",
        "printer_settings_id",
        "print_settings_id",
        "filament_settings_id",
        "setting_id",
    ):
        value = _slicer_profile_name_from_value(payload.get(key))
        if value:
            names.append(value)
    return _dedupe_preserve_order(names)


def _string_values_from_any(value: Any) -> list[str]:
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []

    if isinstance(value, (list, tuple)):
        out: list[str] = []
        for item in value:
            out.extend(_string_values_from_any(item))
        return out

    if isinstance(value, dict):
        out: list[str] = []
        for key in ("name", "id", "value", "setting_id", "printer_settings_id"):
            out.extend(_string_values_from_any(value.get(key)))
        return out

    return []


def _profile_tokens_overlap(tokens_a: Iterable[str], tokens_b: Iterable[str]) -> bool:
    aa = [str(t or "").strip() for t in tokens_a if str(t or "").strip()]
    bb = [str(t or "").strip() for t in tokens_b if str(t or "").strip()]
    if not aa or not bb:
        return False

    for a in aa:
        for b in bb:
            if a == b or (a in b) or (b in a):
                return True
    return False


def _uploaded_machine_profile_names() -> list[str]:
    names: list[str] = []
    for profile_path in _list_slicer_profile_files(SLICER_PROFILE_PRINTER_DIR, {".json"}):
        payload = _read_profile_json_payload(profile_path)
        if not _profile_payload_is_usable(payload, "machine"):
            continue

        if payload is not None:
            names.extend(_profile_json_name_candidates(payload))

        stem_name = str(profile_path.stem or "").strip()
        if stem_name:
            names.append(stem_name)

    return _dedupe_preserve_order(names)


def _profile_payload_is_usable(payload: Optional[dict[str, Any]], expected_type: str) -> bool:
    if payload is None:
        return not bool(expected_type)

    payload_type = str(payload.get("type") or "").strip().lower()
    if expected_type and payload_type != expected_type:
        return False

    from_value = str(payload.get("from") or "").strip().lower()
    if from_value == "unsupported":
        return False

    instantiation = str(payload.get("instantiation") or "").strip().lower()
    if expected_type and instantiation in {"false", "0", "no"}:
        return False

    return True


def _studio_profile_files(profile_dir: Path) -> list[Path]:
    # Studio also stores filament presets by printer and vendor (P1P, SUNLU, ...).
    files = profile_dir.rglob("*.json") if profile_dir.name.lower() == "filament" else profile_dir.glob("*.json")
    return sorted((p for p in files if p.is_file()), key=lambda p: (p.name.casefold(), str(p)))


def _list_profile_names_from_dir(profile_dir: Path) -> list[str]:
    names: list[str] = []
    try:
        files = _studio_profile_files(profile_dir)
    except Exception:
        return names

    expected_type = _expected_profile_type_for_dir(profile_dir)

    for profile_file in files:
        payload = _read_profile_json_payload(profile_file)
        if not _profile_payload_is_usable(payload, expected_type):
            continue

        name = ""
        if payload is not None:
            candidates = _profile_json_name_candidates(payload)
            if candidates:
                name = str(candidates[0] or "").strip()

        if not name:
            name = str(profile_file.stem or "").strip()

        if name:
            names.append(name)
    return names


def _extract_float_numbers(value: Any, max_items: int = 64) -> list[float]:
    if max_items <= 0:
        return []

    out: list[float] = []

    def _append_number(num: Any) -> None:
        try:
            parsed = float(num)
        except Exception:
            return
        if not math.isfinite(parsed):
            return
        out.append(parsed)

    if isinstance(value, bool):
        return out

    if isinstance(value, (int, float)):
        _append_number(value)
        return out[:max_items]

    if isinstance(value, str):
        for match in re.finditer(r"[-+]?\d+(?:\.\d+)?", value):
            _append_number(match.group(0))
            if len(out) >= max_items:
                break
        return out[:max_items]

    if isinstance(value, (list, tuple)):
        for item in value:
            if len(out) >= max_items:
                break
            out.extend(_extract_float_numbers(item, max_items=max_items - len(out)))
        return out[:max_items]

    return out


def _normalize_bed_size_pair(width_mm: Any, depth_mm: Any) -> Optional[tuple[float, float]]:
    numbers_w = _extract_float_numbers(width_mm, max_items=1)
    numbers_d = _extract_float_numbers(depth_mm, max_items=1)
    if not numbers_w or not numbers_d:
        return None

    width = abs(float(numbers_w[0]))
    depth = abs(float(numbers_d[0]))
    if not math.isfinite(width) or not math.isfinite(depth):
        return None

    if width < 40 or depth < 40:
        return None
    if width > 2000 or depth > 2000:
        return None

    return (round(width, 3), round(depth, 3))


def _extract_planar_size_mm(value: Any) -> Optional[tuple[float, float]]:
    if value is None:
        return None

    if isinstance(value, dict):
        pair_keys = (
            ("width", "depth"),
            ("bed_width", "bed_depth"),
            ("x", "y"),
            ("size_x", "size_y"),
            ("max_x", "max_y"),
            ("machine_width", "machine_depth"),
            ("machine_max_x", "machine_max_y"),
        )
        for key_w, key_d in pair_keys:
            if key_w not in value and key_d not in value:
                continue
            result = _normalize_bed_size_pair(value.get(key_w), value.get(key_d))
            if result:
                return result
        return None

    numbers = _extract_float_numbers(value, max_items=200)
    if len(numbers) < 2:
        return None

    if len(numbers) >= 4 and len(numbers) % 2 == 0:
        xs = numbers[0::2]
        ys = numbers[1::2]
        width = max(xs) - min(xs)
        depth = max(ys) - min(ys)
        result = _normalize_bed_size_pair(width, depth)
        if result:
            return result

    return _normalize_bed_size_pair(numbers[0], numbers[1])


def _extract_printer_bed_size_mm(payload: Optional[dict[str, Any]]) -> Optional[tuple[float, float]]:
    if payload is None:
        return None

    direct_pairs = (
        ("bed_width", "bed_depth"),
        ("machine_width", "machine_depth"),
        ("machine_max_x", "machine_max_y"),
        ("max_print_x", "max_print_y"),
        ("printable_width", "printable_depth"),
        ("build_volume_x", "build_volume_y"),
    )
    for key_w, key_d in direct_pairs:
        if key_w not in payload and key_d not in payload:
            continue
        result = _normalize_bed_size_pair(payload.get(key_w), payload.get(key_d))
        if result:
            return result

    composite_fields = (
        "bed_shape",
        "printable_area",
        "printable_shape",
        "machine_size",
        "machine_size_mm",
        "build_volume",
        "plate_size",
        "max_print_size",
        "work_area",
    )
    for key in composite_fields:
        if key not in payload:
            continue
        result = _extract_planar_size_mm(payload.get(key))
        if result:
            return result

    for container_key in ("bed", "plate", "machine", "volume", "printable"):
        container = payload.get(container_key)
        if not isinstance(container, dict):
            continue
        result = _extract_planar_size_mm(container)
        if result:
            return result

    return None


def _collect_printer_profile_bed_sizes(profile_root: str = "") -> dict[str, dict[str, float]]:
    profile_dirs: list[tuple[str, Path]] = []

    env_profile_root = str(BAMBUSTUDIO_PROFILE_ROOT or "").strip()
    if env_profile_root:
        env_machine_dir = Path(env_profile_root) / "machine"
        if env_machine_dir.exists() and env_machine_dir.is_dir():
            profile_dirs.append(("profile_root", env_machine_dir))

    root_value = str(profile_root or "").strip()
    if root_value:
        discovered_machine_dir = Path(root_value) / "machine"
        if discovered_machine_dir.exists() and discovered_machine_dir.is_dir():
            profile_dirs.append(("discovered", discovered_machine_dir))

    beds: dict[str, dict[str, float]] = {}
    for machine_dir in dict.fromkeys(path for _, path in profile_dirs):
        files = _list_slicer_profile_files(machine_dir, {".json"})
        for profile_path in files:
            payload = _read_profile_json_payload(profile_path)
            if not _profile_payload_is_usable(payload, "machine"):
                continue

            effective = slice_materials.machine_settings(profile_path, _read_profile_json_payload)
            bed_size = _extract_printer_bed_size_mm(effective)
            height = _extract_float_numbers(effective.get("printable_height"), max_items=1)
            if not bed_size:
                continue

            names: list[str] = []
            if payload is not None:
                names.extend(_profile_json_name_candidates(payload))
            stem_name = str(profile_path.stem or "").strip()
            if stem_name:
                names.append(stem_name)

            unique_names = _dedupe_preserve_order(names)
            if not unique_names:
                continue

            for name in unique_names:
                if not _normalize_profile_token(name):
                    continue

                beds[name] = {
                    "width_mm": float(bed_size[0]),
                    "depth_mm": float(bed_size[1]),
                }
                if height and 1 <= height[0] <= 2000:
                    beds[name]["height_mm"] = height[0]

    return beds


def _read_bambustudio_profiles() -> dict:
    printers: list[str] = []
    print_profiles: list[str] = []
    filament_profiles: list[str] = []

    parse_error = ""
    source = "appimage"
    config_path_raw = ""
    profile_root = ""

    try:
        executable = _resolve_bambustudio_executable()
        discovered_root = _find_bambu_profile_root(executable)
        if discovered_root:
            profile_root = str(discovered_root)
            printers.extend(_list_profile_names_from_dir(discovered_root / "machine"))
            print_profiles.extend(_list_profile_names_from_dir(discovered_root / "process"))
            filament_profiles.extend(_list_profile_names_from_dir(discovered_root / "filament"))
    except Exception as exc:
        parse_error = str(exc)
    if not profile_root and not parse_error:
        parse_error = "Kunne ikke finde Bambu Studio profilmappe."

    printer_beds = _collect_printer_profile_bed_sizes(profile_root=profile_root)

    return {
        "source": source,
        "config_path": config_path_raw,
        "profile_root": profile_root,
        "parse_error": parse_error,
        "printers": _dedupe_preserve_order(printers),
        "print_profiles": _dedupe_preserve_order(print_profiles),
        "filament_profiles": _dedupe_preserve_order(filament_profiles),
        "printer_beds": printer_beds,
    }


def _resolve_bambustudio_executable() -> str:
    def _prefer_apprun(path_str: str) -> str:
        p = Path(path_str)
        candidates: list[Path] = [p]
        try:
            resolved = p.resolve(strict=True)
            if resolved not in candidates:
                candidates.insert(0, resolved)
        except Exception:
            pass

        for cand in candidates:
            try:
                parts_lower = [part.lower() for part in cand.parts]
            except Exception:
                continue
            if (
                len(parts_lower) >= 3
                and parts_lower[-3] == "appdir"
                and parts_lower[-2] == "bin"
                and parts_lower[-1] in {"bambu-studio", "bambustudio"}
            ):
                app_run = cand.parent.parent / "AppRun"
                if app_run.is_file():
                    return str(app_run)

        return str(candidates[0]) if candidates else path_str

    configured = str(BAMBUSTUDIO_BIN or "").strip()
    if not configured:
        raise RuntimeError("BAMBUSTUDIO_BIN er ikke konfigureret")

    candidate_path = Path(configured)
    if candidate_path.is_file():
        return _prefer_apprun(str(candidate_path))

    if configured.lower() in {"bambu-studio", "bambustudio"}:
        for alt in ("bambu-studio-console", "BambuStudio-console", "bambu-studio", "BambuStudio"):
            resolved_alt = shutil.which(alt)
            if resolved_alt:
                return _prefer_apprun(resolved_alt)

    resolved = shutil.which(configured)
    if resolved:
        return _prefer_apprun(resolved)

    raise RuntimeError(f"BambuStudio blev ikke fundet: {configured}")


def _extract_gcode_from_3mf_archive(archive_path: Path, output_gcode: Path) -> bool:
    if not archive_path.exists() or not archive_path.is_file():
        return False

    try:
        with zipfile.ZipFile(archive_path, "r") as zf:
            infos = [info for info in zf.infolist() if not info.is_dir()]
            if not infos:
                return False

            gcode_candidates = [
                info
                for info in infos
                if ".gcode" in Path(info.filename.lower()).name or info.filename.lower().endswith(".gcode")
            ]
            if not gcode_candidates:
                return False

            # Prefer explicit .gcode files and then larger candidates.
            best = max(
                gcode_candidates,
                key=lambda info: (
                    1 if info.filename.lower().endswith(".gcode") else 0,
                    info.file_size,
                ),
            )

            with zf.open(best, "r") as src, output_gcode.open("wb") as dst:
                shutil.copyfileobj(src, dst)
    except Exception:
        return False

    try:
        return output_gcode.exists() and output_gcode.is_file() and output_gcode.stat().st_size > 0
    except Exception:
        return False


def _is_bambu_sliced_3mf_path(path: Path) -> bool:
    return bool(re.search(r"\.gcode(?:_\d+)?\.3mf$", str(path.name or "").strip().lower()))


def _sliced_3mf_contains_gcode(archive_path: Path) -> bool:
    if not archive_path.exists() or not archive_path.is_file():
        return False
    try:
        with zipfile.ZipFile(archive_path, "r") as zf:
            # A .gcode.md5 sidecar alone is not a printable plate. Stream each
            # plate to check ZIP CRC and Studio's checksum without buffering it.
            plates = [item for item in zf.infolist()
                      if re.fullmatch(r"Metadata/plate_[0-9]+[.]gcode", item.filename)]
            if not plates:
                return False
            for plate in plates:
                if not plate.file_size:
                    return False
                checksum = hashlib.md5(usedforsecurity=False)
                with zf.open(plate) as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        checksum.update(chunk)
                sidecar = plate.filename + ".md5"
                if sidecar in zf.namelist():
                    if zf.getinfo(sidecar).file_size > 128:
                        return False
                    expected = zf.read(sidecar).decode("ascii").strip().lower()
                    if checksum.hexdigest() != expected:
                        return False
            return True
    except Exception:
        return False


_SLICED_3MF_FALLBACK_THUMB_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+XhFoAAAAASUVORK5CYII="
)
_SLICED_3MF_PLATE_THUMB_SIZE_PX = 512
_SLICED_3MF_PLATE_THUMB_SMALL_SIZE_PX = 256


def _normalize_sliced_3mf_thumb_bytes(raw: Any) -> Optional[bytes]:
    if isinstance(raw, bytearray):
        raw = bytes(raw)
    if not isinstance(raw, bytes):
        return None
    if not raw or len(raw) > THREEMF_THUMBNAIL_MAX_IMAGE_BYTES:
        return None
    return raw


def _resize_sliced_3mf_thumb_png(image_data: bytes, *, size_px: int) -> Optional[bytes]:
    if Image is None or ImageOps is None:
        return None
    normalized_input = _normalize_sliced_3mf_thumb_bytes(image_data)
    if not normalized_input:
        return None

    try:
        safe_size_px = max(96, int(size_px or THUMB_SIZE_PX))
        resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS", getattr(Image, "LANCZOS", 1))
        with Image.open(io.BytesIO(normalized_input)) as src_img:
            img = ImageOps.exif_transpose(src_img)
            img = img.convert("RGBA")
            img = ImageOps.contain(img, (safe_size_px, safe_size_px), method=resampling)
            canvas = Image.new("RGBA", (safe_size_px, safe_size_px), (15, 23, 33, 255))
            offset = ((safe_size_px - img.width) // 2, (safe_size_px - img.height) // 2)
            canvas.alpha_composite(img, offset)
            out = io.BytesIO()
            canvas.save(out, format="PNG")
        return _normalize_sliced_3mf_thumb_bytes(out.getvalue())
    except Exception:
        return None


def _render_sliced_3mf_plate_thumb_png(source_model_path: Optional[Path], *, size_px: int) -> Optional[bytes]:
    if source_model_path is None:
        return None

    source_path = Path(source_model_path)
    if not source_path.exists() or not source_path.is_file():
        return None

    source_ext = str(source_path.suffix or "").lower()
    render_source = source_path

    try:
        with tempfile.TemporaryDirectory(prefix="slice-plate-thumb-", dir=str(DATA_DIR)) as tmp:
            tmp_dir = Path(tmp)
            output_png = tmp_dir / "plate.png"

            if source_ext == ".3mf" and _write_3mf_embedded_thumbnail(source_path, output_png, size_px=size_px):
                return _normalize_sliced_3mf_thumb_bytes(output_png.read_bytes())
            if source_ext in {".lys", ".lyt"} and _write_lys_embedded_thumbnail(source_path, output_png, size_px=size_px):
                return _normalize_sliced_3mf_thumb_bytes(output_png.read_bytes())
            if source_ext == ".pwscene" and _write_pwscene_embedded_thumbnail(source_path, output_png, size_px=size_px):
                return _normalize_sliced_3mf_thumb_bytes(output_png.read_bytes())

            if source_ext == ".stl" and _mesh_render_source_exceeds_limit(source_path):
                if _render_large_stl_thumbnail(
                    source_path,
                    output_png,
                    size_px=size_px,
                    face_limit=THUMB_FAST_RENDER_FACE_LIMIT,
                ):
                    return _normalize_sliced_3mf_thumb_bytes(output_png.read_bytes())

            _ensure_mesh_render_source_within_limit(source_path, context="Slice plate thumbnail")
            if source_ext in {".step", ".stp"}:
                converted_obj, _convert_error = _convert_step_to_obj(source_path, tmp_dir)
                if not converted_obj:
                    return None
                render_source = converted_obj

            _render_mesh_thumbnail(
                render_source,
                output_png,
                size_px=size_px,
                face_limit=THUMB_FAST_RENDER_FACE_LIMIT,
            )
            if output_png.exists() and output_png.is_file() and output_png.stat().st_size > 0:
                return _normalize_sliced_3mf_thumb_bytes(output_png.read_bytes())
    except Exception:
        return None

    return None


def _build_sliced_3mf_plate_thumb_payloads(source_model_path: Optional[Path]) -> tuple[Optional[bytes], Optional[bytes]]:
    full_png = _render_sliced_3mf_plate_thumb_png(
        source_model_path,
        size_px=_SLICED_3MF_PLATE_THUMB_SIZE_PX,
    )
    if not full_png:
        return None, None

    small_png = _resize_sliced_3mf_thumb_png(
        full_png,
        size_px=_SLICED_3MF_PLATE_THUMB_SMALL_SIZE_PX,
    )
    if not small_png:
        small_png = full_png
    return full_png, small_png


def _sliced_3mf_missing_relationship_targets(archive_path: Path) -> Optional[list[str]]:
    if not archive_path.exists() or not archive_path.is_file():
        return []

    try:
        with zipfile.ZipFile(archive_path, "r") as zf:
            entries = {
                str(info.filename or "").replace("\\", "/").lstrip("/")
                for info in zf.infolist()
                if not info.is_dir()
            }
            missing: list[str] = []
            for info in zf.infolist():
                if info.is_dir():
                    continue
                rel_name = str(info.filename or "").replace("\\", "/")
                if not rel_name.lower().endswith(".rels"):
                    continue
                try:
                    rel_text = zf.read(info).decode("utf-8", errors="ignore")
                except Exception:
                    continue
                for raw_target in re.findall(r"Target\s*=\s*[\"']([^\"']+)[\"']", rel_text, flags=re.IGNORECASE):
                    target = str(raw_target or "").strip().replace("\\", "/").lstrip("/")
                    if not target:
                        continue
                    if target not in entries:
                        missing.append(target)
            return sorted(set(missing))
    except Exception:
        return None


def _repair_sliced_3mf_archive(archive_path: Path, *, source_model_path: Optional[Path] = None) -> bool:
    missing_before = _sliced_3mf_missing_relationship_targets(archive_path)
    if missing_before is None:
        # If we cannot inspect the archive, do not block slicing on this guard.
        return True
    if not missing_before:
        return True

    repairable_targets = sorted(
        {
            target
            for target in missing_before
            if target.lower().startswith("metadata/") and target.lower().endswith(".png")
        }
    )
    if not repairable_targets:
        return False

    plate_thumb_png = _SLICED_3MF_FALLBACK_THUMB_PNG
    plate_thumb_small_png = plate_thumb_png
    generated_full_png, generated_small_png = _build_sliced_3mf_plate_thumb_payloads(source_model_path)
    if generated_full_png:
        plate_thumb_png = generated_full_png
        plate_thumb_small_png = generated_small_png or generated_full_png

    try:
        with zipfile.ZipFile(archive_path, "a", compression=zipfile.ZIP_DEFLATED) as zf:
            existing = {
                str(info.filename or "").replace("\\", "/").lstrip("/")
                for info in zf.infolist()
                if not info.is_dir()
            }
            for target in repairable_targets:
                if target in existing:
                    continue
                png_payload = plate_thumb_small_png if "_small." in target.lower() else plate_thumb_png
                zf.writestr(target, png_payload)
    except Exception:
        return False

    missing_after = _sliced_3mf_missing_relationship_targets(archive_path)
    if missing_after is None:
        return True
    return not missing_after


def _adopt_sliced_3mf_archive(source_3mf: Path, output_3mf: Path, *, source_model_path: Optional[Path] = None) -> bool:
    if not _sliced_3mf_contains_gcode(source_3mf):
        return False
    try:
        output_3mf.parent.mkdir(parents=True, exist_ok=True)
        if source_3mf.resolve() != output_3mf.resolve():
            shutil.copyfile(source_3mf, output_3mf)
        if not _repair_sliced_3mf_archive(output_3mf, source_model_path=source_model_path):
            return False
        return output_3mf.exists() and output_3mf.is_file() and output_3mf.stat().st_size > 0
    except Exception:
        return False


def _store_slice_progress(observer: Optional[slice_progress.Progress]) -> None:
    if observer is None:
        return
    try:
        update = observer.poll()
        if update:
            with closing(get_conn()) as conn:
                conn.execute("UPDATE slice_jobs SET progress=? WHERE file_id=? AND job_id=?",
                             (json.dumps(update), *_slice_context.job))
                conn.commit()
    except (OSError, sqlite3.Error):
        # A missing progress sample must not interrupt slicing.
        app.logger.warning("Could not save slice progress", exc_info=True)


def _run_bambu_with_runtime_fallback(command: list[str], executable: str) -> tuple[subprocess.CompletedProcess[str], str]:
    def _run_slice_cmd(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        _check_slice_job()
        deadline = time.monotonic() + BAMBUSTUDIO_ATTEMPT_TIMEOUT_SEC
        # The Docker launcher runs Xvfb, a shell and Studio. Terminate the
        # entire session so a canceled job cannot keep consuming CPU.
        with (slice_progress.observe(cmd, hasattr(_slice_context, "job")) as (args, env, observer),
              subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                               text=True, start_new_session=(os.name == "posix")) as child):
            try:
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(cmd, BAMBUSTUDIO_ATTEMPT_TIMEOUT_SEC)
                    try:
                        stdout, stderr = child.communicate(timeout=min(remaining, 0.25))
                        _store_slice_progress(observer)
                        _check_slice_job()
                        return subprocess.CompletedProcess(cmd, child.returncode, stdout, stderr)
                    except subprocess.TimeoutExpired:
                        _check_slice_job()
                        _store_slice_progress(observer)
            except BaseException:
                if os.name == "posix":
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                else:
                    child.kill()
                child.communicate()
                raise

    def _resolve_exec_candidate(raw: str) -> str:
        value = str(raw or "").strip()
        if not value:
            return ""
        path = Path(value)
        if path.is_file():
            return str(path)
        return str(shutil.which(value) or "")

    try:
        proc = _run_slice_cmd(command)
    except SliceCanceled:
        raise
    except subprocess.TimeoutExpired:
        raise RuntimeError("BambuStudio timeout")
    except FileNotFoundError:
        raise RuntimeError(f"BambuStudio blev ikke fundet: {executable}")
    except Exception as exc:
        raise RuntimeError(f"Kunne ikke starte BambuStudio: {exc}")

    details = (proc.stderr or proc.stdout or "Ukendt fejl").strip()

    if proc.returncode != 0 and "error while loading shared libraries" in details.lower():
        seen_execs: set[str] = {str(executable)}
        fallback_execs = [
            "/opt/bambu-studio/appdir/AppRun",
            "/opt/bambu-studio/appdir/bin/bambu-studio-console",
            "bambu-studio-console",
            "BambuStudio-console",
            "bambu-studio",
            "BambuStudio",
        ]
        for raw_exec in fallback_execs:
            candidate = _resolve_exec_candidate(raw_exec)
            if not candidate or candidate in seen_execs:
                continue
            seen_execs.add(candidate)

            alt_cmd = [candidate, *command[1:]]
            try:
                alt_proc = _run_slice_cmd(alt_cmd)
            except SliceCanceled:
                raise
            except Exception:
                continue

            if alt_proc.returncode == 0:
                return alt_proc, ""

            alt_details = (alt_proc.stderr or alt_proc.stdout or "").strip()
            if alt_details:
                details = f"{details}\nFallback {candidate} -> {alt_details}".strip()

    return proc, details


def _copy_gcode_from_outputdir(output_dir: Path, output_gcode: Path) -> bool:
    if not output_dir.exists() or not output_dir.is_dir():
        return False
    try:
        candidates = [
            path
            for path in output_dir.rglob("*.gcode")
            if path.is_file() and path.stat().st_size > 0
        ]
    except Exception:
        candidates = []
    if not candidates:
        return False

    def _gcode_sort_key(path: Path) -> tuple[int, int, str]:
        name = path.name.lower()
        preferred = 0 if name == "plate_1.gcode" else 1
        try:
            size_rank = -int(path.stat().st_size)
        except Exception:
            size_rank = 0
        return (preferred, size_rank, name)

    selected = sorted(candidates, key=_gcode_sort_key)[0]
    output_gcode.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(selected, output_gcode)
    return output_gcode.exists() and output_gcode.is_file() and output_gcode.stat().st_size > 0


def _slice_stl_to_gcode_fast(
    input_stl: Path,
    output_gcode: Path,
    debug_trace: Optional[list[dict[str, Any]]] = None,
) -> None:
    if not input_stl.exists() or not input_stl.is_file():
        raise RuntimeError("STL filen findes ikke på disk")

    executable = _resolve_bambustudio_executable()
    base_cmd = [executable]
    _trace: Callable[[str, Optional[dict[str, Any]]], None] = (
        lambda event, data=None: _record_slice_debug_event(debug_trace, event, data)
    )

    config_path_text = _effective_bambustudio_config_path()
    config_load_args: list[str] = []
    if config_path_text:
        config_path = Path(config_path_text)
        if not config_path.exists() or not config_path.is_file():
            raise RuntimeError(f"Slicer config-fil findes ikke: {config_path}")
        config_load_args = ["--load", str(config_path)]

    h2s_profile_args: list[str] = []
    try:
        h2s_profile_args = _build_modern_profile_args(
            executable,
            BAMBUSTUDIO_FAST_PRINTER_PROFILE,
            BAMBUSTUDIO_FAST_PRINT_PROFILE,
            BAMBUSTUDIO_FAST_FILAMENT_PROFILE,
            prefer_uploaded=False,
            auto_pick_when_blank=False,
            process_overrides={},
            preferred_extruder_id_hint=0,
        )
    except Exception as exc:
        _trace(
            "fast-h2s-profile-error",
            {
                "printer_profile": BAMBUSTUDIO_FAST_PRINTER_PROFILE,
                "print_profile": BAMBUSTUDIO_FAST_PRINT_PROFILE,
                "filament_profile": BAMBUSTUDIO_FAST_FILAMENT_PROFILE,
                "error": str(exc),
            },
        )

    prefer_sliced_3mf = _is_bambu_sliced_3mf_path(output_gcode)
    output_dir = output_gcode.parent / f"{output_gcode.stem}.fast-slice-output"
    temp_3mf = output_gcode if prefer_sliced_3mf else output_gcode.with_suffix(".fast-slice.gcode.3mf")
    legacy_cmd = [*base_cmd, *config_load_args]
    attempts: list[tuple[str, list[str], str]] = []
    if h2s_profile_args:
        attempts.append(
            (
                "fast-h2s-3mf",
                [*base_cmd, "--slice", "0", *h2s_profile_args, "--export-3mf", str(temp_3mf), str(input_stl)],
                "3mf",
            )
        )
        if not prefer_sliced_3mf:
            attempts.append(
                (
                    "fast-h2s-outputdir",
                    [*base_cmd, "--slice", "0", *h2s_profile_args, "--outputdir", str(output_dir), str(input_stl)],
                    "gcode-dir",
                )
            )
    if config_load_args:
        attempts.append(
            (
                "fast-config-3mf",
                [*base_cmd, *config_load_args, "--slice", "0", "--export-3mf", str(temp_3mf), str(input_stl)],
                "3mf",
            )
        )
        if not prefer_sliced_3mf:
            attempts.append(
                (
                    "fast-config-outputdir",
                    [*base_cmd, *config_load_args, "--slice", "0", "--outputdir", str(output_dir), str(input_stl)],
                    "gcode-dir",
                )
            )
    attempts.append(
        (
            "fast-raw-3mf",
            [*base_cmd, "--slice", "0", "--export-3mf", str(temp_3mf), str(input_stl)],
            "3mf",
        )
    )
    if not prefer_sliced_3mf:
        attempts.extend(
            [
                (
                    "fast-legacy-export-gcode",
                    [*legacy_cmd, "--export-gcode", "--output", str(output_gcode), str(input_stl)],
                    "gcode",
                ),
                (
                    "fast-legacy-export-gcode-underscore",
                    [*legacy_cmd, "--export_gcode", "--output", str(output_gcode), str(input_stl)],
                    "gcode",
                ),
                (
                    "fast-raw-outputdir",
                    [*base_cmd, "--slice", "0", "--outputdir", str(output_dir), str(input_stl)],
                    "gcode-dir",
                ),
            ]
        )
    _trace(
        "fast-slice-input",
        {
            "input_stl": str(input_stl),
            "output_gcode": str(output_gcode),
            "executable": executable,
            "config_path": config_path_text,
            "fast_printer_profile": BAMBUSTUDIO_FAST_PRINTER_PROFILE,
            "fast_print_profile": BAMBUSTUDIO_FAST_PRINT_PROFILE,
            "fast_filament_profile": BAMBUSTUDIO_FAST_FILAMENT_PROFILE,
            "h2s_profile_args": h2s_profile_args,
            "attempts": [{"label": label, "mode": mode, "cmd": cmd} for label, cmd, mode in attempts],
        },
    )

    errors: list[str] = []
    for label, cmd, mode in attempts:
        try:
            output_gcode.unlink(missing_ok=True)
            temp_3mf.unlink(missing_ok=True)
            shutil.rmtree(output_dir, ignore_errors=True)
        except Exception:
            pass
        if mode == "gcode-dir":
            try:
                output_dir.mkdir(parents=True, exist_ok=True)
            except Exception:
                pass

        _trace("fast-attempt-start", {"attempt_label": label, "mode": mode, "cmd": cmd})
        proc, details = _run_bambu_with_runtime_fallback(cmd, executable)
        details = details.strip()
        _trace(
            "fast-attempt-result",
            {
                "attempt_label": label,
                "mode": mode,
                "returncode": int(proc.returncode),
                "details": details,
            },
        )

        if proc.returncode != 0:
            errors.append(f"{label} (rc={int(proc.returncode)}): {details[:350]}")
            continue

        if mode == "gcode":
            if output_gcode.exists() and output_gcode.is_file() and output_gcode.stat().st_size > 0:
                _trace(
                    "fast-slice-success",
                    {
                        "source": label,
                        "mode": mode,
                        "output_gcode": str(output_gcode),
                        "output_bytes": int(output_gcode.stat().st_size),
                    },
                )
                return
            errors.append(f"{label}: kommandoen kørte men lavede ingen G-code output")
            continue

        if mode == "gcode-dir":
            if _copy_gcode_from_outputdir(output_dir, output_gcode):
                _trace(
                    "fast-slice-success",
                    {
                        "source": label,
                        "mode": mode,
                        "output_gcode": str(output_gcode),
                        "output_bytes": int(output_gcode.stat().st_size),
                        "outputdir": str(output_dir),
                    },
                )
                return
            errors.append(f"{label}: kommandoen kørte men lavede ingen G-code i outputdir")
            continue

        if mode == "3mf":
            accepted_3mf = (
                _adopt_sliced_3mf_archive(
                    temp_3mf,
                    output_gcode,
                    source_model_path=input_stl,
                )
                if prefer_sliced_3mf
                else _extract_gcode_from_3mf_archive(temp_3mf, output_gcode)
            )
            if accepted_3mf:
                if not prefer_sliced_3mf:
                    try:
                        temp_3mf.unlink(missing_ok=True)
                    except Exception:
                        pass
                _trace(
                    "fast-slice-success",
                    {
                        "source": label,
                        "mode": mode,
                        "output_file": str(output_gcode),
                        "output_bytes": int(output_gcode.stat().st_size) if output_gcode.exists() else 0,
                        "source_3mf": str(temp_3mf),
                    },
                )
                return
            if temp_3mf.exists() and temp_3mf.is_file() and temp_3mf.stat().st_size > 0:
                errors.append(f"{label}: 3MF blev lavet men indeholdt ingen embedded G-code")
            else:
                errors.append(f"{label}: kommandoen kørte men lavede ingen 3MF output")

    raise RuntimeError("Fast slice fejlede: " + " | ".join(errors[-6:]))


def _normalize_profile_token(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").strip().lower())


def _find_bambu_profile_root(executable: str) -> Optional[Path]:
    candidates: list[Path] = [
        Path("/opt/bambu-studio/appdir/usr/resources/profiles/BBL"),
        Path("/opt/bambu-studio/appdir/resources/profiles/BBL"),
        Path("/opt/bambu-studio/resources/profiles/BBL"),
    ]

    env_profile_root = str(BAMBUSTUDIO_PROFILE_ROOT or "").strip()
    if env_profile_root:
        candidates.insert(0, Path(env_profile_root))

    def _is_profile_root(path: Path) -> bool:
        try:
            return (path / "machine").is_dir() and (path / "process").is_dir() and (path / "filament").is_dir()
        except Exception:
            return False

    raw_executable = str(executable or "").strip()
    if raw_executable:
        exe_path = Path(raw_executable)
        try:
            if exe_path.exists():
                exe_path = exe_path.resolve()
        except Exception:
            pass

        candidates.extend(
            [
                exe_path.parent / "usr" / "resources" / "profiles" / "BBL",
                exe_path.parent / "resources" / "profiles" / "BBL",
                exe_path.parent.parent / "usr" / "resources" / "profiles" / "BBL",
                exe_path.parent.parent / "resources" / "profiles" / "BBL",
                exe_path.parent.parent.parent / "usr" / "resources" / "profiles" / "BBL",
                exe_path.parent.parent.parent / "resources" / "profiles" / "BBL",
            ]
        )

    seen: set[str] = set()
    for candidate in candidates:
        key = str(candidate)
        if key in seen:
            continue
        seen.add(key)
        if candidate.exists() and candidate.is_dir() and _is_profile_root(candidate):
            return candidate

    scan_roots: list[Path] = [Path("/opt/bambu-studio")]
    if raw_executable:
        scan_roots.extend(
            [
                Path(raw_executable).parent,
                Path(raw_executable).parent.parent,
                Path(raw_executable).parent.parent.parent,
            ]
        )

    scanned: set[str] = set()
    for scan_root in scan_roots:
        key = str(scan_root)
        if key in scanned:
            continue
        scanned.add(key)

        try:
            if not scan_root.exists() or not scan_root.is_dir():
                continue
        except Exception:
            continue

        try:
            for found in scan_root.rglob("BBL"):
                try:
                    if found.name != "BBL":
                        continue
                    parent = found.parent.name.lower()
                    if parent != "profiles":
                        continue
                    if _is_profile_root(found):
                        return found
                except Exception:
                    continue
        except Exception:
            continue

    return None


def _pick_profile_json(
    profile_dir: Path,
    requested_name: str,
    fallback_first: bool = True,
    machine_profile_json: str = "",
    process_profile_json: str = "",
) -> str:
    try:
        # Exact Studio selections should not require decoding 2,000 other
        # presets, or fuzzy matching against a different printer variant.
        name = str(requested_name or "").strip()
        # Studio stores a slash in display names as either a space or a dash.
        exact_file = profile_dir / (name.replace("/", " ") + ".json")
        if "/" in name and not exact_file.is_file():
            exact_file = profile_dir / (name.replace("/", "-") + ".json")
        exact = name and not fallback_first and exact_file.parent == profile_dir
        if exact and exact_file.is_file():
            files = [exact_file]
        elif exact and profile_dir.name.lower() == "filament":
            matches = [folder / exact_file.name for folder in profile_dir.iterdir()
                       if folder.is_dir() and (folder / exact_file.name).is_file()]
            files = matches or _studio_profile_files(profile_dir)
        else:
            files = _studio_profile_files(profile_dir)
    except Exception:
        return ""

    if not files:
        return ""

    def _profile_json_tokens(profile_json: str) -> list[str]:
        raw_path = str(profile_json or "").strip()
        if not raw_path:
            return []

        profile_path = Path(raw_path)
        payload = _read_profile_json_payload(profile_path)
        names: list[str] = []
        if payload is not None:
            names.extend(_profile_json_name_candidates(payload))

        stem_name = str(profile_path.stem or "").strip()
        if stem_name:
            names.append(stem_name)

        return [
            token
            for token in _dedupe_preserve_order(_normalize_profile_token(name) for name in names)
            if token
        ]

    def _compatibility_tokens(payload: Optional[dict[str, Any]], keys: tuple[str, ...]) -> list[str]:
        if payload is None:
            return []

        names: list[str] = []
        for key in keys:
            names.extend(_string_values_from_any(payload.get(key)))

        return [
            token
            for token in _dedupe_preserve_order(_normalize_profile_token(name) for name in names)
            if token
        ]

    def _extract_nozzle_hint(value: Any) -> str:
        raw = str(value or "").strip()
        if not raw:
            return ""
        match = re.search(r"(\d+(?:[.,]\d+)?)\s*nozzle\b", raw, flags=re.IGNORECASE)
        if not match:
            return ""
        return _normalize_slice_nozzle_diameter(match.group(1))

    def _candidate_nozzle_hints(path: Path, payload: Optional[dict[str, Any]]) -> list[str]:
        names: list[str] = [str(path.stem or "").strip()]
        if payload is not None:
            names = [*_profile_json_name_candidates(payload), *names]
        hints: list[str] = []
        for name in names:
            hint = _extract_nozzle_hint(name)
            if hint:
                hints.append(hint)
        return _dedupe_preserve_order(hints)

    def _profile_nozzle_hint_from_json(profile_json: str) -> str:
        raw_path = str(profile_json or "").strip()
        if not raw_path:
            return ""
        profile_path = Path(raw_path)
        payload = _read_profile_json_payload(profile_path)
        names: list[str] = []
        if payload is not None:
            names.extend(_profile_json_name_candidates(payload))
        stem_name = str(profile_path.stem or "").strip()
        if stem_name:
            names.append(stem_name)
        for name in names:
            hint = _extract_nozzle_hint(name)
            if hint:
                return hint
        return ""

    expected_type = _expected_profile_type_for_dir(profile_dir)
    candidates: list[tuple[Path, list[str], Optional[dict[str, Any]]]] = []
    for path in files:
        payload = _read_profile_json_payload(path)
        if not _profile_payload_is_usable(payload, expected_type):
            continue

        name_candidates: list[str] = [str(path.stem or "").strip()]
        if payload is not None:
            name_candidates = [*_profile_json_name_candidates(payload), *name_candidates]

        token_candidates = _dedupe_preserve_order(_normalize_profile_token(name) for name in name_candidates)
        tokens = [token for token in token_candidates if token]
        if not tokens:
            continue

        candidates.append((path, tokens, payload))

    if expected_type == "process" and machine_profile_json:
        machine_tokens = _profile_json_tokens(machine_profile_json)

        if machine_tokens:
            compatible_candidates: list[tuple[Path, list[str], Optional[dict[str, Any]]]] = []
            for path, tokens, payload in candidates:
                if payload is None:
                    compatible_candidates.append((path, tokens, payload))
                    continue

                compatible_tokens = _compatibility_tokens(payload, ("compatible_printers", "compatible_printer"))

                # If no explicit compatibility list exists, keep candidate as-is.
                if not compatible_tokens or _profile_tokens_overlap(compatible_tokens, machine_tokens):
                    compatible_candidates.append((path, tokens, payload))

            if compatible_candidates:
                candidates = compatible_candidates
            elif str(requested_name or "").strip():
                candidates = []

    if expected_type == "filament":
        machine_tokens = _profile_json_tokens(machine_profile_json)
        process_tokens = _profile_json_tokens(process_profile_json)

        if machine_tokens or process_tokens:
            compatible_candidates: list[tuple[Path, list[str], Optional[dict[str, Any]]]] = []
            for path, tokens, payload in candidates:
                if payload is None:
                    compatible_candidates.append((path, tokens, payload))
                    continue

                compatible = True
                if machine_tokens:
                    compatible_printer_tokens = _compatibility_tokens(
                        payload,
                        ("compatible_printers", "compatible_printer", "compatible_machines", "compatible_machine"),
                    )
                    if compatible_printer_tokens and not _profile_tokens_overlap(compatible_printer_tokens, machine_tokens):
                        compatible = False

                if compatible and process_tokens:
                    compatible_process_tokens = _compatibility_tokens(
                        payload,
                        (
                            "compatible_processes",
                            "compatible_process",
                            "compatible_prints",
                            "compatible_print",
                            "compatible_print_profiles",
                            "compatible_print_profile",
                        ),
                    )
                    if compatible_process_tokens and not _profile_tokens_overlap(compatible_process_tokens, process_tokens):
                        compatible = False

                if compatible:
                    compatible_candidates.append((path, tokens, payload))

            if compatible_candidates:
                candidates = compatible_candidates
            elif str(requested_name or "").strip():
                candidates = []

    if name and not fallback_first and expected_type:
        # A stale saved selection must not silently resolve to a partially matching
        # material, nozzle or machine. Display names can differ from filenames.
        for path, _, payload in candidates:
            if payload and name.casefold() in {v.casefold() for v in _profile_json_name_candidates(payload)}:
                return str(path)
        return ""

    requested_nozzle = _extract_nozzle_hint(requested_name)
    requested_has_nozzle = bool(requested_nozzle)
    machine_nozzle = _profile_nozzle_hint_from_json(machine_profile_json) if expected_type == "filament" else ""
    effective_nozzle = requested_nozzle or machine_nozzle
    if effective_nozzle and candidates:
        nozzle_candidates: list[tuple[Path, list[str], Optional[dict[str, Any]]]] = []
        for path, tokens, payload in candidates:
            hints = _candidate_nozzle_hints(path, payload)
            if not hints or effective_nozzle in hints:
                nozzle_candidates.append((path, tokens, payload))
        if nozzle_candidates:
            candidates = nozzle_candidates

    if not candidates:
        return str(files[0]) if fallback_first else ""

    wanted = _normalize_profile_token(requested_name)
    if wanted:
        if expected_type == "filament" and machine_nozzle and not requested_has_nozzle:
            nozzle_superset_matches: list[tuple[Path, int]] = []
            for path, tokens, payload in candidates:
                hints = _candidate_nozzle_hints(path, payload)
                if hints and machine_nozzle not in hints:
                    continue
                lengths = [len(token) for token in tokens if (wanted in token) and (token != wanted)]
                if lengths:
                    nozzle_superset_matches.append((path, min(lengths)))
            if nozzle_superset_matches:
                nozzle_superset_matches.sort(key=lambda item: (item[1], item[0].name.lower()))
                return str(nozzle_superset_matches[0][0])

        exact = [path for path, tokens, _payload in candidates if wanted in tokens]
        if exact:
            return str(exact[0])

        subset_matches: list[tuple[Path, int]] = []
        for path, tokens, _payload in candidates:
            lengths = [len(token) for token in tokens if token in wanted]
            if lengths:
                subset_matches.append((path, max(lengths)))
        if subset_matches:
            subset_matches.sort(key=lambda item: (-item[1], item[0].name.lower()))
            return str(subset_matches[0][0])

        superset_matches: list[tuple[Path, int]] = []
        for path, tokens, _payload in candidates:
            lengths = [len(token) for token in tokens if wanted in token]
            if lengths:
                superset_matches.append((path, min(lengths)))
        if superset_matches:
            superset_matches.sort(key=lambda item: (item[1], item[0].name.lower()))
            return str(superset_matches[0][0])

        if not fallback_first:
            return ""

    return str(candidates[0][0]) if fallback_first else ""


def _resolve_selected_profile_jsons(
    executable: str,
    printer_profile: str,
    print_profile: str,
    filament_profile: str,
    prefer_uploaded: bool = False,
    auto_pick_when_blank: bool = True,
) -> tuple[str, str, str]:
    discovered_profile_root: Optional[Path] = None

    machine_json = ""
    process_json = ""
    filament_json = getattr(_slice_context, "filaments", {}).get(filament_profile, "")

    strict_machine = bool(str(printer_profile or "").strip()) or not auto_pick_when_blank
    strict_process = bool(str(print_profile or "").strip()) or not auto_pick_when_blank
    strict_filament = bool(str(filament_profile or "").strip()) or not auto_pick_when_blank

    if prefer_uploaded:
        machine_json = _pick_profile_json(
            SLICER_PROFILE_PRINTER_DIR,
            printer_profile,
            fallback_first=not strict_machine,
        )
        process_json = _pick_profile_json(
            SLICER_PROFILE_PRINT_SETTINGS_DIR,
            print_profile,
            fallback_first=not strict_process,
            machine_profile_json=machine_json,
        )
        filament_json = _pick_profile_json(
            SLICER_PROFILE_FILAMENT_DIR,
            filament_profile,
            fallback_first=not strict_filament,
            machine_profile_json=machine_json,
            process_profile_json=process_json,
        )

    if (not machine_json) or (not process_json) or (not filament_json):
        discovered_profile_root = _find_bambu_profile_root(executable)

    if discovered_profile_root:
        if not machine_json:
            machine_json = _pick_profile_json(
                discovered_profile_root / "machine",
                printer_profile,
                fallback_first=not strict_machine,
            )

        if not process_json:
            process_json = _pick_profile_json(
                discovered_profile_root / "process",
                print_profile,
                fallback_first=not strict_process,
                machine_profile_json=machine_json,
            )

        if not filament_json:
            filament_json = _pick_profile_json(
                discovered_profile_root / "filament",
                filament_profile,
                fallback_first=not strict_filament,
                machine_profile_json=machine_json,
                process_profile_json=process_json,
            )

    return (
        _materialize_bambu_cli_profile_json(executable, machine_json, "machine"),
        _materialize_bambu_cli_profile_json(executable, process_json, "process"),
        _materialize_bambu_cli_profile_json(executable, filament_json, "filament"),
    )


def _prefer_bambu_cli_full_profile_json(profile_json: str) -> str:
    profile_value = str(profile_json or "").strip()
    if not profile_value:
        return ""

    profile_path = Path(profile_value)
    kind = str(profile_path.parent.name or "").strip().lower()
    if kind not in {"machine", "process", "filament"}:
        return profile_value

    # Bambu ships preset deltas in machine/process/filament, while CLI loading
    # expects the corresponding resolved JSONs from the *_full profile folders.
    full_profile_path = profile_path.parent.with_name(f"{kind}_full") / profile_path.name
    if full_profile_path.exists() and full_profile_path.is_file():
        return str(full_profile_path)
    return profile_value


def _candidate_slicer_profile_dirs_for_kind(
    executable: str,
    kind: str,
    current_path: Optional[Path] = None,
) -> list[Path]:
    normalized_kind = str(kind or "").strip().lower()
    uploaded_dir = {
        "machine": SLICER_PROFILE_PRINTER_DIR,
        "process": SLICER_PROFILE_PRINT_SETTINGS_DIR,
        "filament": SLICER_PROFILE_FILAMENT_DIR,
    }.get(normalized_kind)

    out: list[Path] = []
    if current_path is not None:
        out.append(current_path.parent)
    if uploaded_dir is not None:
        out.append(uploaded_dir)
    try:
        discovered_root = _find_bambu_profile_root(executable)
    except Exception:
        discovered_root = None
    if discovered_root:
        out.append(discovered_root / normalized_kind)

    deduped: list[Path] = []
    seen: set[str] = set()
    for path in out:
        try:
            key = str(path.resolve()) if path.exists() else str(path)
        except Exception:
            key = str(path)
        if key in seen:
            continue
        seen.add(key)
        if path.exists() and path.is_dir():
            deduped.append(path)
    return deduped


def _inherited_slicer_profile_path(
    inherits_name: str,
    current_path: Path,
    profile_dirs: list[Path],
) -> Optional[Path]:
    requested = str(inherits_name or "").strip()
    if not requested or "\\" in requested or ":" in requested:
        return None

    filename = requested if requested.lower().endswith(".json") else f"{requested}.json"
    names = [filename.replace("/", " "), filename.replace("/", "-")] if "/" in filename else [filename]
    for profile_dir in [current_path.parent, *profile_dirs]:
        for disk_name in names:
            candidate = profile_dir / disk_name
            if candidate.is_file():
                if "/" in requested and (_read_profile_json_payload(candidate) or {}).get("name") != requested:
                    continue
                return candidate

    for profile_dir in [current_path.parent, *profile_dirs]:
        candidate = _pick_profile_json(profile_dir, requested, fallback_first=False)
        if candidate:
            candidate_path = Path(candidate)
            if candidate_path.exists() and candidate_path.is_file():
                return candidate_path
    return None


def _resolve_effective_slicer_profile_payload(
    executable: str,
    profile_json: str,
    kind: str,
    max_depth: int = 16,
) -> tuple[dict[str, Any], list[str]]:
    start_path = Path(str(profile_json or "").strip())
    normalized_kind = str(kind or "").strip().lower()
    if (
        normalized_kind not in {"machine", "process", "filament"}
        or not start_path.exists()
        or not start_path.is_file()
    ):
        return {}, []

    profile_dirs = _candidate_slicer_profile_dirs_for_kind(
        executable,
        normalized_kind,
        current_path=start_path,
    )
    chain: list[str] = []
    visited: set[str] = set()

    def _walk(path: Path, depth: int) -> dict[str, Any]:
        if depth > max_depth:
            return {}

        try:
            path_key = str(path.resolve())
        except Exception:
            path_key = str(path)
        if path_key in visited:
            return {}
        visited.add(path_key)

        payload = _read_profile_json_payload(path)
        if not isinstance(payload, dict):
            return {}

        merged_payload: dict[str, Any] = {}
        for inherits_name in _slicer_profile_names_from_value(payload.get("inherits")):
            parent_path = _inherited_slicer_profile_path(inherits_name, path, profile_dirs)
            if parent_path is None:
                continue
            parent_payload = _walk(parent_path, depth + 1)
            merged_payload = _deep_merge_process_profile_payload(merged_payload, parent_payload)

        # Studio applies the base, each included template in order, then
        # the preset itself. The CLI cannot resolve includes after relocation.
        if normalized_kind == "filament" and isinstance(payload.get("include"), list):
            for name in payload.pop("include"):
                if not isinstance(name, str) or not re.fullmatch(r"fdm_filament_template_\w+", name):
                    raise ValueError("Ugyldig filamentskabelon")
                template = next((folder / (name + ".json") for folder in profile_dirs
                                 if (folder / (name + ".json")).is_file()), None)
                contents = _read_profile_json_payload(template) if template else None
                if not contents or contents.get("type") != "filament" or contents.get("name") != name:
                    raise ValueError(f"Mangler filamentskabelon {name}")
                chain.append(str(template))
                merged_payload.update({k: v for k, v in contents.items()
                                       if k not in {"name", "type", "instantiation", "from", "inherits", "include"}})
        # Studio 02.09.00.89 ships an invalid "V" token in this one override.
        # Ignore that token, preserving the numeric value from Bambu ASA @base.
        if (normalized_kind == "filament" and payload.get("name") == "Bambu ASA @BBL X1 0.6 nozzle"
                and payload.get("textured_plate_temp_initial_layer") == ["V"]
                and "textured_plate_temp_initial_layer" in merged_payload):
            payload.pop("textured_plate_temp_initial_layer")
        # Flatten included machine scripts before moving the profile outside BBL.
        if normalized_kind == "machine" and isinstance(payload.get("include"), list):
            for name in payload.pop("include"):
                if not isinstance(name, str) or Path(name).name != name or "\\" in name:
                    raise ValueError("Ugyldig maskinskabelon")
                template = path.with_name(name + ".json")
                script = _read_profile_json_payload(template)
                if not script:
                    raise ValueError(f"Mangler maskinskabelon {name}")
                chain.append(str(template))
                merged_payload.update({k: v for k, v in script.items() if k.endswith("_gcode")})
        merged_payload = _deep_merge_process_profile_payload(merged_payload, payload)
        chain.append(str(path))
        return merged_payload if isinstance(merged_payload, dict) else {}

    return _walk(start_path, 0), chain


def _materialize_bambu_cli_profile_json(executable: str, profile_json: str, kind: str) -> str:
    preferred_profile = _prefer_bambu_cli_full_profile_json(profile_json)
    profile_path = Path(str(preferred_profile or "").strip())
    if not preferred_profile or not profile_path.exists() or not profile_path.is_file():
        return preferred_profile
    if str(profile_path.parent.name or "").strip().lower().endswith("_full"):
        return preferred_profile

    payload, chain = _resolve_effective_slicer_profile_payload(
        executable,
        preferred_profile,
        kind,
    )
    if not isinstance(payload, dict) or len(chain) <= 1:
        return preferred_profile

    fingerprint_parts: list[str] = [str(kind or "").strip().lower()]
    for chain_path_value in chain:
        chain_path = Path(chain_path_value)
        try:
            stat = chain_path.stat()
            fingerprint_parts.append(f"{chain_path.resolve()}:{int(stat.st_mtime_ns)}:{int(stat.st_size)}")
        except Exception:
            fingerprint_parts.append(str(chain_path))
    digest = hashlib.sha256("|".join(fingerprint_parts).encode("utf-8")).hexdigest()[:20]
    target = BAMBU_EFFECTIVE_PROFILE_DIR / f"{str(kind or 'profile').strip().lower()}-{digest}.json"
    encoded = (json.dumps(payload, ensure_ascii=False, indent=4) + "\n").encode("utf-8")

    try:
        BAMBU_EFFECTIVE_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.is_file() and target.read_bytes() == encoded:
            return str(target)
        temp_target = target.with_suffix(f"{target.suffix}.{secrets.token_hex(8)}.tmp")
        temp_target.write_bytes(encoded)
        temp_target.replace(target)
        return str(target)
    except Exception:
        try:
            temp_target.unlink(missing_ok=True)
        except Exception:
            pass
        return preferred_profile


def _count_profile_extruder_hint_items(value: Any) -> int:
    if value is None:
        return 0

    # Prefer counting distinct extruder IDs (1,2,...) over raw list length.
    # Some profiles contain repeated per-setting values (e.g. "1,1,1,1,1"),
    # which should still represent a single extruder mapping.
    numeric_tokens = _extract_float_numbers(value, max_items=64)
    extruder_ids: set[int] = set()
    for token in numeric_tokens:
        rounded = int(round(float(token)))
        if rounded <= 0:
            continue
        if abs(float(token) - float(rounded)) > 1e-6:
            continue
        extruder_ids.add(rounded)
    if extruder_ids:
        return len(extruder_ids)

    if isinstance(value, (list, tuple, set)):
        compact = [item for item in value if str(item or "").strip()]
        return len(compact)
    if isinstance(value, dict):
        best = 0
        for nested in value.values():
            best = max(best, _count_profile_extruder_hint_items(nested))
        return best

    text = str(value or "").strip()
    if not text:
        return 0

    split_tokens = [part.strip() for part in re.split(r"[;,|]", text) if part.strip()]
    if len(split_tokens) > 1:
        return len(split_tokens)

    numeric_tokens = _extract_float_numbers(value, max_items=8)
    if len(numeric_tokens) > 1:
        return len(numeric_tokens)

    return 1


def _infer_required_extruder_count_for_slice(machine_json: str, process_json: str) -> int:
    detected = 0
    machine_detected = 0

    for json_path, is_machine in ((machine_json, True), (process_json, False)):
        path = Path(str(json_path or "").strip())
        if not path.exists() or not path.is_file():
            continue
        payload = _read_profile_json_payload(path)
        if not isinstance(payload, dict):
            continue

        count_value = payload.get("extruder_count")
        if count_value is not None:
            try:
                parsed_count = int(float(str(count_value).strip()))
            except Exception:
                parsed_count = 0
            detected = max(detected, parsed_count)
            if is_machine:
                machine_detected = max(machine_detected, parsed_count)

        for hint_key in ("print_extruder_id", "printer_extruder_id"):
            if hint_key not in payload:
                continue
            detected = max(detected, _count_profile_extruder_hint_items(payload.get(hint_key)))

    profile_text = f"{machine_json} {process_json}".lower()
    if "h2d" in profile_text:
        detected = max(detected, 2)
        machine_detected = max(machine_detected, 2)
    elif detected <= 1 and any(token in profile_text for token in ("dual", "idex")):
        detected = 2

    # Never expand filaments beyond the machine's own extruder count when known.
    if machine_detected > 0:
        detected = min(detected, machine_detected)

    return max(1, detected)


def _expand_load_filaments_for_extruders(load_filaments: str, extruder_count: int) -> str:
    parts = [part.strip() for part in str(load_filaments or "").split(";") if part.strip()]
    if not parts:
        return ""
    wanted = max(1, int(extruder_count or 1))
    if len(parts) >= wanted:
        return ";".join(parts[:wanted])
    expanded = list(parts)
    while len(expanded) < wanted:
        expanded.append(expanded[-1])
    return ";".join(expanded)


_PROCESS_PROFILE_META_KEYS = {
    "type",
    "from",
    "name",
    "inherits",
    "setting_id",
    "print_settings_id",
    "process_settings_id",
    "printer_settings_id",
    "filament_settings_id",
    "instantiation",
    "description",
    "author",
    "version",
    "created_at",
    "updated_at",
    "uuid",
    "compatible_printers",
    "compatible_printer",
    "compatible_processes",
    "compatible_process",
    "compatible_print_profiles",
    "compatible_print_profile",
    "compatible_prints",
    "compatible_print",
    "compatible_machines",
    "compatible_machine",
}

_PROCESS_SETTINGS_CONTAINER_KEYS = (
    "settings",
    "setting_values",
    "values",
    "process_settings",
    "print_settings",
    "config",
    "parameters",
    "params",
)


def _normalize_process_setting_scalar(value: Any) -> Optional[Any]:
    if isinstance(value, bool):
        return bool(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            number = float(value)
        except Exception:
            return None
        if not math.isfinite(number):
            return None
        if isinstance(value, int):
            return int(value)
        return round(number, 6)
    if isinstance(value, str):
        return str(value)
    return None


def _dedupe_process_setting_scalars(values: Iterable[Any], max_items: int = 128) -> list[Any]:
    out: list[Any] = []
    seen: set[str] = set()
    for raw in values:
        normalized = _normalize_process_setting_scalar(raw)
        if normalized is None:
            continue
        key = f"{type(normalized).__name__}:{normalized}"
        if key in seen:
            continue
        seen.add(key)
        out.append(normalized)
        if len(out) >= max_items:
            break
    return out


def _extract_process_setting_value_and_options(raw_value: Any) -> tuple[Optional[Any], list[Any]]:
    scalar = _normalize_process_setting_scalar(raw_value)
    if scalar is not None:
        return scalar, []

    if isinstance(raw_value, (list, tuple)):
        choices = _dedupe_process_setting_scalars(raw_value)
        if not choices:
            nested_choices: list[Any] = []
            for item in raw_value:
                nested_value, _nested_options = _extract_process_setting_value_and_options(item)
                if nested_value is not None:
                    nested_choices.append(nested_value)
            choices = _dedupe_process_setting_scalars(nested_choices)
        if not choices:
            return None, []
        if len(choices) == 1:
            return choices[0], []
        return choices[0], choices

    if isinstance(raw_value, dict):
        preferred_value: Optional[Any] = None
        for key in ("current", "selected", "value", "default"):
            if key not in raw_value:
                continue
            preferred_value = _normalize_process_setting_scalar(raw_value.get(key))
            if preferred_value is not None:
                break

        choices: list[Any] = []
        for key in ("options", "choices", "enum", "allowed_values", "values", "items"):
            if key not in raw_value:
                continue
            value = raw_value.get(key)
            if isinstance(value, (list, tuple)):
                choices = _dedupe_process_setting_scalars(value)
                if not choices:
                    nested_choices: list[Any] = []
                    for item in value:
                        nested_value, _nested_options = _extract_process_setting_value_and_options(item)
                        if nested_value is not None:
                            nested_choices.append(nested_value)
                    choices = _dedupe_process_setting_scalars(nested_choices)
            else:
                parsed_single = _normalize_process_setting_scalar(value)
                choices = [parsed_single] if parsed_single is not None else []
            if choices:
                break

        if preferred_value is None and choices:
            preferred_value = choices[0]

        if preferred_value is None:
            return None, []

        if choices:
            normalized_choices = _dedupe_process_setting_scalars([preferred_value, *choices])
            if len(normalized_choices) > 1:
                return preferred_value, normalized_choices
        return preferred_value, []

    return None, []


def _extract_effective_process_settings_from_payload(payload: Optional[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, list[Any]]]:
    if not isinstance(payload, dict):
        return {}, {}

    settings: dict[str, Any] = {}
    setting_options: dict[str, list[Any]] = {}

    visited_nodes: set[int] = set()

    def _normalize_setting_key(raw_key: Any, include_meta_keys: bool) -> str:
        key = str(raw_key or "").strip()[:120]
        if not key:
            return ""
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", key):
            return ""
        if not include_meta_keys and key in _PROCESS_PROFILE_META_KEYS:
            return ""
        return key

    def _record_setting(key_raw: Any, value_raw: Any, include_meta_keys: bool) -> bool:
        key = _normalize_setting_key(key_raw, include_meta_keys)
        if not key:
            return False

        value, options = _extract_process_setting_value_and_options(value_raw)
        if value is None:
            return False

        settings[key] = value
        if len(options) > 1:
            setting_options[key] = options
        return True

    def _extract_list_setting_entry(item: Any) -> tuple[str, Any]:
        if not isinstance(item, dict):
            return "", None

        entry_key = ""
        for key_name in ("key", "name", "id", "setting", "setting_key", "parameter", "param"):
            raw_name = item.get(key_name)
            if raw_name is None:
                continue
            candidate = str(raw_name).strip()
            if candidate:
                entry_key = candidate
                break

        if not entry_key:
            return "", None

        value_payload: Any = item
        for value_key in ("value", "current", "selected", "default"):
            if value_key in item:
                value_payload = item.get(value_key)
                break

        return entry_key, value_payload

    def _walk(node: Any, include_meta_keys: bool, depth: int) -> None:
        if len(settings) >= 2500:
            return
        if depth > 10:
            return

        if isinstance(node, dict):
            node_id = id(node)
            if node_id in visited_nodes:
                return
            visited_nodes.add(node_id)

            for key_raw, value_raw in node.items():
                key = _normalize_setting_key(key_raw, include_meta_keys)
                if not key:
                    continue

                if isinstance(value_raw, (list, tuple)):
                    consumed_list_entries = False
                    for item in value_raw:
                        item_key, item_value = _extract_list_setting_entry(item)
                        if item_key and _record_setting(item_key, item_value, include_meta_keys=True):
                            consumed_list_entries = True
                            if len(settings) >= 2500:
                                return
                            continue
                        if isinstance(item, (dict, list, tuple)):
                            _walk(item, include_meta_keys=True, depth=depth + 1)
                            if len(settings) >= 2500:
                                return
                    if consumed_list_entries:
                        continue

                if _record_setting(key, value_raw, include_meta_keys):
                    if len(settings) >= 2500:
                        return
                    continue

                if isinstance(value_raw, (dict, list, tuple)):
                    _walk(value_raw, include_meta_keys=True, depth=depth + 1)
                    if len(settings) >= 2500:
                        return
            return

        if isinstance(node, (list, tuple)):
            for item in node:
                if isinstance(item, (dict, list, tuple)):
                    _walk(item, include_meta_keys=include_meta_keys, depth=depth + 1)
                    if len(settings) >= 2500:
                        return

    _walk(payload, include_meta_keys=False, depth=0)

    for container_key in _PROCESS_SETTINGS_CONTAINER_KEYS:
        nested = payload.get(container_key)
        if isinstance(nested, (dict, list, tuple)):
            _walk(nested, include_meta_keys=True, depth=1)
            if len(settings) >= 2500:
                break

    return settings, setting_options


def _candidate_process_profile_dirs(executable: str, include_uploaded: bool = False) -> list[Path]:
    out: list[Path] = []
    if include_uploaded and SLICER_PROFILE_PRINT_SETTINGS_DIR.exists() and SLICER_PROFILE_PRINT_SETTINGS_DIR.is_dir():
        out.append(SLICER_PROFILE_PRINT_SETTINGS_DIR)

    discovered_root = _find_bambu_profile_root(executable)
    if discovered_root:
        discovered_process_dir = discovered_root / "process"
        if discovered_process_dir.exists() and discovered_process_dir.is_dir():
            out.append(discovered_process_dir)

    deduped: list[Path] = []
    seen: set[str] = set()
    for path in out:
        key = str(path.resolve()) if path.exists() else str(path)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(path)
    return deduped


def _resolve_effective_process_profile_settings(
    executable: str,
    process_json: str,
    machine_json: str = "",
    include_uploaded: bool = False,
    max_depth: int = 12,
) -> tuple[dict[str, Any], dict[str, list[Any]], list[str]]:
    start_path = Path(str(process_json or "").strip())
    if not start_path.exists() or not start_path.is_file():
        return {}, {}, []

    profile_dirs = _candidate_process_profile_dirs(executable, include_uploaded=include_uploaded)
    if not profile_dirs:
        profile_dirs = [start_path.parent]

    chain: list[str] = []
    visited: set[str] = set()

    def _resolve_parent_profile_path(inherits_name: str, current_path: Path) -> Optional[Path]:
        requested = str(inherits_name or "").strip()
        if not requested:
            return None

        machine_hints = [str(machine_json or "").strip(), ""]

        for profile_dir in profile_dirs:
            for machine_hint in machine_hints:
                candidate = _pick_profile_json(
                    profile_dir,
                    requested,
                    fallback_first=False,
                    machine_profile_json=machine_hint,
                )
                if candidate:
                    candidate_path = Path(candidate)
                    if candidate_path.exists() and candidate_path.is_file():
                        return candidate_path

        for machine_hint in machine_hints:
            same_dir = _pick_profile_json(
                current_path.parent,
                requested,
                fallback_first=False,
                machine_profile_json=machine_hint,
            )
            if same_dir:
                candidate_path = Path(same_dir)
                if candidate_path.exists() and candidate_path.is_file():
                    return candidate_path
        return None

    def _walk(path: Path, depth: int) -> tuple[dict[str, Any], dict[str, list[Any]]]:
        if depth > max_depth:
            return {}, {}

        path_key = str(path.resolve())
        if path_key in visited:
            return {}, {}
        visited.add(path_key)

        payload = _read_profile_json_payload(path)
        if not isinstance(payload, dict):
            chain.append(str(path))
            return {}, {}

        merged_settings: dict[str, Any] = {}
        merged_options: dict[str, list[Any]] = {}

        inherits_names = _slicer_profile_names_from_value(payload.get("inherits"))
        if not inherits_names:
            inherits_names = _slicer_profile_names_from_value(payload.get("from"))
        for inherits_name in inherits_names:
            parent_path = _resolve_parent_profile_path(inherits_name, path)
            if parent_path is None:
                continue
            parent_settings, parent_options = _walk(parent_path, depth + 1)
            merged_settings.update(parent_settings)
            merged_options.update(parent_options)

        current_settings, current_options = _extract_effective_process_settings_from_payload(payload)
        merged_settings.update(current_settings)
        for key, options in current_options.items():
            merged_options[key] = options

        chain.append(str(path))
        return merged_settings, merged_options

    resolved_settings, resolved_options = _walk(start_path, 0)
    return resolved_settings, resolved_options, chain


def _deep_merge_process_profile_payload(base: Any, patch: Any) -> Any:
    if isinstance(base, dict) and isinstance(patch, dict):
        merged: dict[str, Any] = dict(base)
        for key, value in patch.items():
            if key in merged:
                merged[key] = _deep_merge_process_profile_payload(merged.get(key), value)
            else:
                merged[key] = value
        return merged
    return patch


def _resolve_effective_process_profile_payload(
    executable: str,
    process_json: str,
    machine_json: str = "",
    include_uploaded: bool = False,
    max_depth: int = 12,
) -> tuple[dict[str, Any], list[str]]:
    start_path = Path(str(process_json or "").strip())
    if not start_path.exists() or not start_path.is_file():
        return {}, []

    profile_dirs = _candidate_process_profile_dirs(executable, include_uploaded=include_uploaded)
    if not profile_dirs:
        profile_dirs = [start_path.parent]

    chain: list[str] = []
    visited: set[str] = set()

    def _resolve_parent_profile_path(inherits_name: str, current_path: Path) -> Optional[Path]:
        requested = str(inherits_name or "").strip()
        if not requested:
            return None

        machine_hints = [str(machine_json or "").strip(), ""]

        for profile_dir in profile_dirs:
            for machine_hint in machine_hints:
                candidate = _pick_profile_json(
                    profile_dir,
                    requested,
                    fallback_first=False,
                    machine_profile_json=machine_hint,
                )
                if candidate:
                    candidate_path = Path(candidate)
                    if candidate_path.exists() and candidate_path.is_file():
                        return candidate_path

        for machine_hint in machine_hints:
            same_dir = _pick_profile_json(
                current_path.parent,
                requested,
                fallback_first=False,
                machine_profile_json=machine_hint,
            )
            if same_dir:
                candidate_path = Path(same_dir)
                if candidate_path.exists() and candidate_path.is_file():
                    return candidate_path

        return None

    def _walk(path: Path, depth: int) -> dict[str, Any]:
        if depth > max_depth:
            return {}

        path_key = str(path.resolve())
        if path_key in visited:
            return {}
        visited.add(path_key)

        payload = _read_profile_json_payload(path)
        if not isinstance(payload, dict):
            chain.append(str(path))
            return {}

        merged_payload: dict[str, Any] = {}
        inherits_names = _slicer_profile_names_from_value(payload.get("inherits"))
        if not inherits_names:
            inherits_names = _slicer_profile_names_from_value(payload.get("from"))

        for inherits_name in inherits_names:
            parent_path = _resolve_parent_profile_path(inherits_name, path)
            if parent_path is None:
                continue
            parent_payload = _walk(parent_path, depth + 1)
            merged_payload = _deep_merge_process_profile_payload(merged_payload, parent_payload)

        merged_payload = _deep_merge_process_profile_payload(merged_payload, payload)
        chain.append(str(path))
        return merged_payload if isinstance(merged_payload, dict) else {}

    resolved_payload = _walk(start_path, 0)
    return resolved_payload, chain


# Bundled presets are immutable for the lifetime of the Docker worker.
@lru_cache(maxsize=2)
def _bundled_process_catalog(executable):
    return _collect_process_settings_catalog(executable)


def _collect_process_settings_catalog(
    executable: str,
    include_uploaded: bool = False,
    max_files: int = 800,
) -> tuple[dict[str, Any], dict[str, list[Any]]]:
    profile_dirs = _candidate_process_profile_dirs(executable, include_uploaded=include_uploaded)
    if not profile_dirs:
        return {}, {}

    defaults: dict[str, Any] = {}
    value_samples: dict[str, list[Any]] = {}
    seen_files: set[str] = set()
    scanned_files = 0

    for profile_dir in profile_dirs:
        expected_type = _expected_profile_type_for_dir(profile_dir)
        try:
            files = _studio_profile_files(profile_dir)
        except Exception:
            continue

        for profile_file in files:
            if scanned_files >= max_files:
                break

            try:
                file_key = str(profile_file.resolve())
            except Exception:
                file_key = str(profile_file)
            if file_key in seen_files:
                continue
            seen_files.add(file_key)

            payload = _read_profile_json_payload(profile_file)
            if not _profile_payload_is_usable(payload, expected_type):
                continue
            if not isinstance(payload, dict):
                continue

            scanned_files += 1
            current_settings, current_options = _extract_effective_process_settings_from_payload(payload)

            # Many process JSON files are delta-only and rely on inherits.
            # Expand tiny payloads through effective-resolution to get full key coverage.
            if len(current_settings) <= 4:
                try:
                    resolved_settings, resolved_options, _resolved_chain = _resolve_effective_process_profile_settings(
                        executable,
                        str(profile_file),
                        machine_json="",
                    )
                    if len(resolved_settings) > len(current_settings):
                        current_settings = resolved_settings
                        current_options = resolved_options
                except Exception:
                    pass

            for key, value in current_settings.items():
                if key not in defaults:
                    defaults[key] = value

                existing_samples = value_samples.get(key, [])
                value_samples[key] = _dedupe_process_setting_scalars([*existing_samples, value], max_items=64)

            for key, options in current_options.items():
                if not isinstance(options, list):
                    continue
                existing_samples = value_samples.get(key, [])
                value_samples[key] = _dedupe_process_setting_scalars([*existing_samples, *options], max_items=64)

        if scanned_files >= max_files:
            break

    options_map: dict[str, list[Any]] = {}
    for key, values in value_samples.items():
        deduped = _dedupe_process_setting_scalars(values, max_items=64)
        if len(deduped) > 1:
            options_map[key] = deduped

    return defaults, options_map


def _build_modern_profile_args(
    executable: str,
    printer_profile: str,
    print_profile: str,
    filament_profile: str,
    prefer_uploaded: bool = False,
    load_settings_override: str = "",
    auto_pick_when_blank: bool = True,
    process_overrides: Optional[dict[str, Any]] = None,
    preferred_extruder_id_hint: int = 0,
) -> list[str]:
    args: list[str] = []
    normalized_overrides = _normalize_slice_process_overrides(process_overrides or {})

    def _has_explicit_filament_mapping_overrides() -> bool:
        if not isinstance(normalized_overrides, dict):
            return False
        for key in (
            "filament_map_mode",
            "filament_map",
            "filament_nozzle_map",
            "filament_map_2",
            "filament_volume_map",
        ):
            if key not in normalized_overrides:
                continue
            raw = normalized_overrides.get(key)
            if isinstance(raw, str) and not raw.strip():
                continue
            if raw is None:
                continue
            return True
        return False

    def _mapping_slot_count_from_overrides() -> int:
        if not isinstance(normalized_overrides, dict):
            return 0
        best = 0
        for key in (
            "filament_map",
            "filament_nozzle_map",
            "filament_map_2",
            "filament_volume_map",
        ):
            if key not in normalized_overrides:
                continue
            raw = normalized_overrides.get(key)
            if raw is None:
                continue

            values: list[str] = []
            if isinstance(raw, (list, tuple, set)):
                values = [str(item or "").strip() for item in raw if str(item or "").strip()]
            elif isinstance(raw, str):
                text = raw.strip()
                if not text:
                    continue
                if text.startswith("[") and text.endswith("]"):
                    try:
                        parsed = json.loads(text)
                    except Exception:
                        parsed = None
                    if isinstance(parsed, (list, tuple, set)):
                        values = [str(item or "").strip() for item in parsed if str(item or "").strip()]
                if not values:
                    split_values = [part.strip() for part in re.split(r"[;,|]", text) if part.strip()]
                    if split_values:
                        values = split_values
            else:
                numeric_tokens = _extract_float_numbers(raw, max_items=16)
                if numeric_tokens:
                    values = [f"{token:g}" for token in numeric_tokens]

            if values:
                best = max(best, len(values))
            else:
                best = max(best, 1)

        return best

    def _override_extruder_count_from_overrides() -> int:
        raw = normalized_overrides.get("extruder_count") if isinstance(normalized_overrides, dict) else None
        if raw is None:
            return 0
        try:
            if isinstance(raw, (int, float)) and not isinstance(raw, bool):
                parsed = int(round(float(raw)))
            else:
                nums = _extract_float_numbers(raw, max_items=1)
                parsed = int(round(float(nums[0]))) if nums else 0
        except Exception:
            parsed = 0
        return parsed if parsed > 0 else 0

    def _preferred_single_extruder_from_overrides() -> int:
        for key in ("print_extruder_id", "printer_extruder_id"):
            if key not in normalized_overrides:
                continue
            raw_value = normalized_overrides.get(key)
            if isinstance(raw_value, bool):
                continue
            if isinstance(raw_value, (int, float)) and not isinstance(raw_value, bool):
                try:
                    parsed = int(round(float(raw_value)))
                except Exception:
                    parsed = 0
                return parsed if parsed > 0 else 0
            numbers = _extract_float_numbers(raw_value, max_items=1)
            if numbers:
                try:
                    parsed = int(round(float(numbers[0])))
                except Exception:
                    parsed = 0
                return parsed if parsed > 0 else 0
        return 0

    preferred_extruder_id = _preferred_single_extruder_from_overrides()
    if preferred_extruder_id <= 0:
        try:
            preferred_extruder_id = int(preferred_extruder_id_hint)
        except Exception:
            preferred_extruder_id = 0
    if preferred_extruder_id < 0:
        preferred_extruder_id = 0
    explicit_filament_mapping_overrides = _has_explicit_filament_mapping_overrides()

    effective_load_settings = str(load_settings_override or "").strip() or _effective_bambustudio_load_settings()
    effective_load_filaments = (getattr(_slice_context, "filaments", {}).get(filament_profile)
                                or _effective_bambustudio_load_filaments())

    machine_json = ""
    process_json = ""
    filament_json = ""
    should_resolve_profiles = (
        (not effective_load_settings)
        or (not effective_load_filaments)
        or (preferred_extruder_id > 0)
    )
    if should_resolve_profiles:
        machine_json, process_json, filament_json = _resolve_selected_profile_jsons(
            executable,
            printer_profile,
            print_profile,
            filament_profile,
            prefer_uploaded=prefer_uploaded,
            auto_pick_when_blank=auto_pick_when_blank,
        )

    override_extruders = _override_extruder_count_from_overrides()
    required_extruders = override_extruders or _infer_required_extruder_count_for_slice(machine_json, process_json)
    if required_extruders <= 0:
        required_extruders = 1
    mapping_slot_count = _mapping_slot_count_from_overrides()

    def _desired_filament_slots() -> int:
        if not explicit_filament_mapping_overrides:
            # When the user has picked one H2D nozzle, keep the loaded filament
            # list to the single active material. Duplicating the profile into
            # both slots can make Bambu's multi-extruder mapper reject the job.
            if preferred_extruder_id > 0 and override_extruders <= 1:
                return 1
            return required_extruders
        if mapping_slot_count > 0:
            return max(1, mapping_slot_count)
        if override_extruders > 1:
            return override_extruders
        return 1

    # If caller provided load-filaments explicitly (from env/runtime config),
    # expand it to the required extruder count so dual-extruder profiles do not
    # fail auto mapping when only one filament entry is present.
    if effective_load_filaments:
        desired_filament_slots = _desired_filament_slots()
        effective_load_filaments = _expand_load_filaments_for_extruders(
            effective_load_filaments,
            desired_filament_slots,
        )

    if not effective_load_settings and machine_json:
        explicit_process_selected = bool(str(print_profile or "").strip())
        if explicit_process_selected and process_json:
            args.extend(["--load-settings", f"{machine_json};{process_json}"])
        else:
            # Compatibility mode for auto-process selection: let Bambu pick a
            # matching process for the selected machine instead of forcing
            # potentially incompatible process JSON into --load-settings.
            args.extend(["--load-settings", machine_json])

    if effective_load_settings:
        args.extend(["--load-settings", effective_load_settings])
    if effective_load_filaments:
        args.extend(["--load-filaments", effective_load_filaments])

    if effective_load_settings and effective_load_filaments:
        return args

    if not effective_load_filaments and filament_json:
        desired_filament_slots = _desired_filament_slots()
        effective_filaments = _expand_load_filaments_for_extruders(filament_json, desired_filament_slots)
        args.extend(["--load-filaments", effective_filaments])

    return args


def _normalize_slice_support_mode(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    return normalized if normalized in {"auto", "on", "off"} else "auto"


def _normalize_slice_support_type(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    return normalized if normalized in {"", "tree(auto)", "normal(auto)"} else ""


def _normalize_slice_support_style(value: Any) -> str:
    normalized = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    if normalized in {"tree_slim", "treeslim"}:
        normalized = "tree_slim"
    elif normalized in {"tree_strong", "treestrong"}:
        normalized = "tree_strong"
    elif normalized in {"tree_hybrid", "treehybrid"}:
        normalized = "tree_hybrid"
    elif normalized in {"tree_organic", "treeorganic"}:
        normalized = "tree_organic"
    elif normalized in {"default_style", "auto"}:
        normalized = "default"
    allowed = {
        "",
        "default",
        "grid",
        "snug",
        "tree_slim",
        "tree_strong",
        "tree_hybrid",
        "tree_organic",
    }
    return normalized if normalized in allowed else ""


def _normalize_slice_nozzle_diameter(value: Any) -> str:
    raw = str(value or "").strip().replace(",", ".")
    if not raw:
        return ""
    try:
        parsed = float(raw)
    except Exception:
        return ""
    if not math.isfinite(parsed) or parsed <= 0:
        return ""
    # Keep to common desktop FDM nozzle sizes used by Bambu profiles.
    allowed = {0.2, 0.4, 0.6, 0.8, 1.0}
    rounded = round(parsed, 1)
    if parsed != rounded or rounded not in allowed:
        return ""
    return f"{rounded:.1f}"


def _normalize_slice_nozzle_flow(value: Any) -> str:
    normalized = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    if normalized == "normal":
        normalized = "standard"
    return normalized if normalized in slice_materials.FLOW_NAMES else ""


def _normalize_slice_print_nozzle(value: Any) -> str:
    normalized = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    if not normalized:
        return ""
    if normalized in {"left", "venstre", "l", "1"}:
        return "left"
    if normalized in {"right", "hojre", "højre", "r", "2"}:
        return "right"
    return ""


def _apply_slice_print_nozzle_mapping_overrides(overrides: Any, print_nozzle: Any) -> dict[str, Any]:
    normalized_overrides = _normalize_slice_process_overrides(overrides or {})
    normalized_nozzle = _normalize_slice_print_nozzle(print_nozzle)
    if not normalized_nozzle:
        return normalized_overrides

    extruder_id = 2 if normalized_nozzle == "right" else 1
    mapped = dict(normalized_overrides)
    mapped["print_extruder_id"] = extruder_id
    mapped["printer_extruder_id"] = extruder_id
    # Make the extruder side choice explicit to Bambu's multi-extruder CLI path.
    mapped["filament_map_mode"] = "Manual"
    mapped["filament_map"] = str(extruder_id)
    mapped["filament_nozzle_map"] = str(max(0, extruder_id - 1))
    mapped["filament_volume_map"] = "0"
    return mapped


def _slicer_profile_has_curr_bed_type(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    return bool(str(payload.get("curr_bed_type") or "").strip())


def _slicer_filament_supports_bed_temperature(payload: Any, keys: Iterable[str]) -> bool:
    if not isinstance(payload, dict):
        return False
    for key in keys:
        if key not in payload:
            continue
        if any(float(value) > 0.0 for value in _extract_float_numbers(payload.get(key), max_items=16)):
            return True
    return False


def _split_slicer_bed_types(value: Any) -> set[str]:
    if isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        items = re.split(r"[;,|]", str(value or ""))
    return {
        str(item or "").strip().lower()
        for item in items
        if str(item or "").strip()
    }


def _resolve_slice_curr_bed_type_override(
    executable: str,
    printer_profile: str,
    print_profile: str,
    filament_profile: str,
    auto_pick_when_blank: bool = True,
) -> str:
    try:
        machine_json, process_json, filament_json = _resolve_selected_profile_jsons(
            executable,
            str(printer_profile or "").strip(),
            str(print_profile or "").strip(),
            str(filament_profile or "").strip(),
            prefer_uploaded=False,
            auto_pick_when_blank=auto_pick_when_blank,
        )
    except Exception:
        return ""

    machine_payload = _read_profile_json_payload(Path(machine_json)) if machine_json else None
    process_payload = _read_profile_json_payload(Path(process_json)) if process_json else None
    filament_payload = _read_profile_json_payload(Path(filament_json)) if filament_json else None
    if _slicer_profile_has_curr_bed_type(machine_payload) or _slicer_profile_has_curr_bed_type(process_payload):
        return ""
    if not isinstance(filament_payload, dict):
        return ""

    cool_plate_keys = ("cool_plate_temp", "cool_plate_temp_initial_layer")
    if not any(key in filament_payload for key in cool_plate_keys):
        return ""
    if _slicer_filament_supports_bed_temperature(filament_payload, cool_plate_keys):
        return ""

    blocked_bed_types = _split_slicer_bed_types(
        machine_payload.get("not_support_bed_type") if isinstance(machine_payload, dict) else ""
    )
    candidates = (
        ("Textured PEI Plate", ("textured_plate_temp", "textured_plate_temp_initial_layer")),
        ("Engineering Plate", ("eng_plate_temp", "eng_plate_temp_initial_layer")),
        ("Smooth PEI Plate / High Temp Plate", ("hot_plate_temp", "hot_plate_temp_initial_layer")),
    )
    for bed_type, temperature_keys in candidates:
        if bed_type.lower() in blocked_bed_types:
            continue
        if _slicer_filament_supports_bed_temperature(filament_payload, temperature_keys):
            return bed_type
    return ""


def _slice_printer_uses_dual_nozzle(profile_name: Any) -> bool:
    raw = str(profile_name or "").strip().lower()
    if not raw:
        return False
    compact = re.sub(r"[^a-z0-9]+", "", raw)
    if any(model in compact for model in ("h2d", "h2c", "x2d", "idex")):
        return True
    if "dualnozzle" in compact or "dualextruder" in compact:
        return True
    return bool(re.search(r"\bdual\b", raw) and re.search(r"\b(nozzle|extruder)\b", raw))


def _normalize_slice_process_overrides(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}

    out: dict[str, Any] = {}
    for key_raw, value_raw in raw.items():
        key = str(key_raw or "").strip()[:120]
        if not key:
            continue
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", key):
            continue

        value: Any = None
        if isinstance(value_raw, bool):
            value = bool(value_raw)
        elif isinstance(value_raw, (int, float)) and not isinstance(value_raw, bool):
            try:
                number = float(value_raw)
            except Exception:
                continue
            if not math.isfinite(number):
                continue
            if isinstance(value_raw, int):
                value = int(value_raw)
            else:
                value = float(round(number, 6))
        elif isinstance(value_raw, str):
            value = str(value_raw)[:400]
        else:
            continue

        out[key] = value
        if len(out) >= 400:
            break

    return out


def _default_user_slice_selection() -> dict[str, Any]:
    return {
        "printer_profile": "",
        "print_profile": "",
        "filament_profile": "",
        "support_mode": "auto",
        "support_type": "",
        "support_style": "",
        "nozzle_left_diameter": "",
        "nozzle_right_diameter": "",
        "nozzle_left_flow": "",
        "nozzle_right_flow": "",
        "print_nozzle": "",
        "rotation_x_degrees": 0.0,
        "rotation_y_degrees": 0.0,
        "rotation_z_degrees": 0.0,
        "lift_z_mm": 0.0,
        "bed_width_mm": 0.0,
        "bed_depth_mm": 0.0,
        "process_overrides": {},
    }


def _normalize_user_slice_selection(raw: Any) -> dict[str, Any]:
    source = raw if isinstance(raw, dict) else {}
    normalized = _default_user_slice_selection()

    normalized["printer_profile"] = str(source.get("printer_profile") or "").strip()[:200]
    normalized["print_profile"] = str(source.get("print_profile") or "").strip()[:200]
    normalized["filament_profile"] = str(source.get("filament_profile") or "").strip()[:200]

    normalized["support_mode"] = _normalize_slice_support_mode(source.get("support_mode"))
    normalized["support_type"] = _normalize_slice_support_type(source.get("support_type"))
    normalized["support_style"] = _normalize_slice_support_style(source.get("support_style"))
    if normalized["support_mode"] == "off":
        normalized["support_type"] = ""
        normalized["support_style"] = ""

    normalized["nozzle_left_diameter"] = _normalize_slice_nozzle_diameter(source.get("nozzle_left_diameter"))
    normalized["nozzle_right_diameter"] = _normalize_slice_nozzle_diameter(source.get("nozzle_right_diameter"))
    normalized["nozzle_left_flow"] = _normalize_slice_nozzle_flow(source.get("nozzle_left_flow"))
    normalized["nozzle_right_flow"] = _normalize_slice_nozzle_flow(source.get("nozzle_right_flow"))
    normalized["print_nozzle"] = _normalize_slice_print_nozzle(source.get("print_nozzle"))

    normalized["rotation_x_degrees"] = _normalize_rotation_degrees(source.get("rotation_x_degrees"))
    normalized["rotation_y_degrees"] = _normalize_rotation_degrees(source.get("rotation_y_degrees"))
    normalized["rotation_z_degrees"] = _normalize_rotation_degrees(source.get("rotation_z_degrees"))
    normalized["lift_z_mm"] = _normalize_lift_mm(source.get("lift_z_mm"))
    normalized["bed_width_mm"] = _normalize_bed_size_mm(source.get("bed_width_mm"))
    normalized["bed_depth_mm"] = _normalize_bed_size_mm(source.get("bed_depth_mm"))

    uses_dual_nozzle = _slice_printer_uses_dual_nozzle(
        f"{normalized['printer_profile']} {normalized['print_profile']}"
    )
    if not uses_dual_nozzle:
        normalized["nozzle_right_diameter"] = ""
        normalized["nozzle_right_flow"] = ""
        normalized["print_nozzle"] = ""

    process_overrides = _normalize_slice_process_overrides(source.get("process_overrides"))
    if normalized["print_nozzle"]:
        process_overrides = _apply_slice_print_nozzle_mapping_overrides(
            process_overrides,
            normalized["print_nozzle"],
        )
    else:
        process_overrides.pop("print_extruder_id", None)
        process_overrides.pop("printer_extruder_id", None)

    if not uses_dual_nozzle:
        process_overrides.pop("print_extruder_id", None)
        process_overrides.pop("printer_extruder_id", None)

    normalized["process_overrides"] = process_overrides
    return normalized


def _coerce_process_override_value_like(existing: Any, incoming: Any) -> Any:
    if isinstance(incoming, bool) and not isinstance(existing, (list, tuple)):
        return _profile_bool_setting_value(existing, incoming)
    if isinstance(existing, bool):
        text = str(incoming or "").strip().lower()
        return text in {"1", "true", "yes", "on"}

    if isinstance(existing, int) and not isinstance(existing, bool):
        if isinstance(incoming, (int, float)) and not isinstance(incoming, bool):
            try:
                parsed = int(round(float(incoming)))
                return parsed
            except Exception:
                return existing
        return existing

    if isinstance(existing, float):
        if isinstance(incoming, (int, float)) and not isinstance(incoming, bool):
            try:
                parsed = float(incoming)
                if math.isfinite(parsed):
                    return round(parsed, 6)
            except Exception:
                return existing
        return existing

    if isinstance(existing, str):
        # Fixed percentage fields accept bare numeric values from number inputs.
        # Mixed mm/% and speed/% inputs carry their unit in the text itself.
        if existing.endswith("%") and isinstance(incoming, (int, float)):
            return f"{incoming}%"
        return str(incoming)

    if isinstance(existing, (list, tuple)):
        existing_items = list(existing)
        if not existing_items:
            return [incoming]

        template = existing_items[0]
        if isinstance(template, (list, tuple, dict)):
            return [incoming]

        coerced_item = _coerce_process_override_value_like(template, incoming)
        return [coerced_item for _ in existing_items]

    return incoming


def _profile_bool_setting_value(existing: Any, enabled: bool) -> Any:
    if isinstance(existing, bool):
        return enabled
    if isinstance(existing, (int, float)) and not isinstance(existing, bool):
        return 1 if enabled else 0
    if isinstance(existing, str):
        text = str(existing).strip().lower()
        if text in {"true", "false", "yes", "no", "on", "off"}:
            return "true" if enabled else "false"
        return "1" if enabled else "0"
    return "1" if enabled else "0"


def _resolve_slice_plate_target(overrides: dict[str, Any]) -> int:
    # Bambu multi-extruder manual mapping path is more stable when slicing an
    # explicit plate id (`--slice 1`) instead of `--slice 0` (all plates).
    raw_mode = str((overrides or {}).get("filament_map_mode") or "").strip().lower()
    mode_text = raw_mode.replace("_", " ").replace("-", " ")
    if mode_text in {"manual", "manual map", "nozzle manual", "nozzlemanual"}:
        return 1
    return 0


def _build_support_override_load_settings(
    executable: str,
    output_gcode: Path,
    printer_profile: str,
    print_profile: str,
    filament_profile: str,
    support_mode: str,
    support_type: str,
    support_style: str,
    process_overrides: Optional[dict[str, Any]] = None,
    nozzle_left_diameter: str = "",
    nozzle_right_diameter: str = "",
    nozzle_left_flow: str = "",
    nozzle_right_flow: str = "",
    force_runtime_compat: bool = False,
) -> tuple[str, list[Path], str]:
    normalized_mode = _normalize_slice_support_mode(support_mode)
    normalized_type = _normalize_slice_support_type(support_type)
    normalized_style = _normalize_slice_support_style(support_style)
    normalized_process_overrides = _normalize_slice_process_overrides(process_overrides or {})
    # Keep nozzle-side hints out of temporary process override payloads unless
    # we're explicitly applying filament mapping (3MF-aligned flow).
    mapping_override_keys = {
        "filament_map_mode",
        "filament_map",
        "filament_nozzle_map",
        "filament_map_2",
        "filament_volume_map",
    }
    has_explicit_mapping_overrides = any(
        key in normalized_process_overrides and str(normalized_process_overrides.get(key) or "").strip()
        for key in mapping_override_keys
    )
    exclude_keys = set()
    if not has_explicit_mapping_overrides:
        exclude_keys = {"print_extruder_id", "printer_extruder_id"}
    profile_process_overrides: dict[str, Any] = {
        key: value
        for key, value in normalized_process_overrides.items()
        if key not in exclude_keys
    }
    normalized_nozzle_left_diameter = _normalize_slice_nozzle_diameter(nozzle_left_diameter)
    normalized_nozzle_right_diameter = _normalize_slice_nozzle_diameter(nozzle_right_diameter)
    normalized_nozzle_left_flow = _normalize_slice_nozzle_flow(nozzle_left_flow)
    normalized_nozzle_right_flow = _normalize_slice_nozzle_flow(nozzle_right_flow)

    if normalized_nozzle_right_diameter and not normalized_nozzle_left_diameter:
        normalized_nozzle_left_diameter = normalized_nozzle_right_diameter
    if _slice_printer_uses_dual_nozzle(printer_profile) and (normalized_nozzle_left_flow or normalized_nozzle_right_flow):
        normalized_nozzle_left_flow = normalized_nozzle_left_flow or "standard"
        normalized_nozzle_right_flow = normalized_nozzle_right_flow or "standard"

    # If nozzle settings simply mirror the selected machine defaults, avoid
    # generating a temporary process override file.
    if (
        normalized_mode == "auto"
        and not normalized_type
        and not normalized_style
        and not profile_process_overrides
        and not force_runtime_compat
    ):
        machine_nozzle = ""
        machine_nozzle_match = re.search(
            r"(\d+(?:[.,]\d+)?)\s*nozzle\b",
            str(printer_profile or ""),
            flags=re.IGNORECASE,
        )
        if machine_nozzle_match:
            machine_nozzle = _normalize_slice_nozzle_diameter(machine_nozzle_match.group(1))
        left_d = normalized_nozzle_left_diameter
        right_d = normalized_nozzle_right_diameter or left_d
        left_f = normalized_nozzle_left_flow or "standard"
        right_f = normalized_nozzle_right_flow or left_f
        if (
            machine_nozzle
            and left_d
            and right_d
            and left_d == right_d == machine_nozzle
            and left_f == right_f == "standard"
        ):
            return "", [], ""

    if (
        normalized_mode == "auto"
        and not normalized_type
        and not normalized_style
        and not profile_process_overrides
        and not normalized_nozzle_left_diameter
        and not normalized_nozzle_right_diameter
        and not normalized_nozzle_left_flow
        and not normalized_nozzle_right_flow
        and not force_runtime_compat
    ):
        return "", [], ""

    machine_json, process_json, _filament_json = _resolve_selected_profile_jsons(
        executable,
        str(printer_profile or "").strip(),
        str(print_profile or "").strip(),
        str(filament_profile or "").strip(),
        prefer_uploaded=False,
    )

    if not machine_json or not process_json:
        return "", [], "Profile-overrides kraever machine+process profiler (JSON)."

    process_payload = _read_profile_json_payload(Path(process_json))
    if not isinstance(process_payload, dict):
        return "", [], "Kunne ikke laese valgt process-profil som JSON."

    selected_process_name = str(
        process_payload.get("name")
        or print_profile
        or process_payload.get("print_settings_id")
        or process_payload.get("process_settings_id")
        or process_payload.get("setting_id")
        or "fjord3d-process"
    ).strip()
    if not selected_process_name:
        selected_process_name = "fjord3d-process"

    resolved_payload, _resolved_chain = _resolve_effective_process_profile_payload(
        executable,
        process_json,
        machine_json=machine_json,
    )
    patched_payload = dict(process_payload)
    override_template_payload = (
        dict(resolved_payload)
        if isinstance(resolved_payload, dict) and resolved_payload
        else dict(process_payload)
    )
    # Keep inherits chain so modern Bambu builds can still resolve full process defaults,
    # but force metadata accepted for external JSON files loaded through --load-settings.
    patched_payload["type"] = "process"
    patched_payload["from"] = "user"
    patched_payload["name"] = selected_process_name
    # Studio uses the preset name for print_settings_id in exported projects.
    # setting_id is a separate internal identifier (e.g. GP252).
    patched_payload.setdefault("setting_id", selected_process_name)
    if "print_settings_id" in patched_payload:
        patched_payload["print_settings_id"] = selected_process_name
    if "process_settings_id" in patched_payload:
        patched_payload["process_settings_id"] = selected_process_name

    # Some multi-extruder machine/process combos require these keys to exist explicitly
    # in the loaded process payload (observed on H2D with nozzle_volume_type errors).
    template_settings, _template_options = _extract_effective_process_settings_from_payload(override_template_payload)
    machine_payload = _read_profile_json_payload(Path(machine_json)) if machine_json else None
    patched_machine_payload = dict(machine_payload) if isinstance(machine_payload, dict) else None

    def _dedupe_numbers(values: Iterable[float], max_items: int = 8) -> list[float]:
        out: list[float] = []
        seen: set[str] = set()
        for raw in values:
            try:
                parsed = float(raw)
            except Exception:
                continue
            if not math.isfinite(parsed):
                continue
            key = f"{parsed:.6f}"
            if key in seen:
                continue
            seen.add(key)
            out.append(parsed)
            if len(out) >= max_items:
                break
        return out

    def _dedupe_text_values(values: Iterable[str], max_items: int = 8) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for raw in values:
            text = str(raw or "").strip()
            if not text:
                continue
            key = text.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(text)
            if len(out) >= max_items:
                break
        return out

    def _extract_text_tokens(value: Any, max_items: int = 8) -> list[str]:
        if value is None:
            return []

        out: list[str] = []
        queue: list[Any] = [value]

        while queue and len(out) < max_items:
            current = queue.pop(0)
            if current is None:
                continue
            if isinstance(current, dict):
                queue.extend(current.values())
                continue
            if isinstance(current, (list, tuple, set)):
                queue.extend(list(current))
                continue

            text = str(current or "").strip()
            if not text:
                continue

            if text.startswith("[") and text.endswith("]"):
                try:
                    parsed = json.loads(text)
                except Exception:
                    parsed = None
                if isinstance(parsed, (list, tuple, set, dict)):
                    queue.append(parsed)
                    continue

            split_tokens = [part.strip() for part in re.split(r"[;,|]", text) if part.strip()]
            if len(split_tokens) > 1:
                queue.extend(split_tokens)
                continue

            out.append(text)

        return _dedupe_text_values(out, max_items=max_items)

    def _is_nozzle_volume_enum_candidate(value: Any) -> bool:
        text = str(value or "").strip()
        if not text:
            return False
        if text.startswith("<") and text.endswith(">"):
            return False
        if re.fullmatch(r"[-+]?\d+(?:\.\d+)?", text):
            return False
        return True

    def _canonical_nozzle_volume_type_value(value: Any) -> str:
        text = str(value or "").strip()
        if not text:
            return ""
        normalized = text.lower().replace("-", "_").replace(" ", "_")
        if normalized in {"standard", "normal"}:
            return "Standard"
        if normalized in slice_materials.FLOW_NAMES:
            return slice_materials.flow_name(normalized)
        if normalized == "highflow":
            return "High Flow"
        return text

    def _detect_extruder_count() -> int:
        forced_from_override = 0
        try:
            raw_forced = profile_process_overrides.get("extruder_count")
            if raw_forced is not None:
                forced_from_override = int(float(str(raw_forced).strip()))
        except Exception:
            forced_from_override = 0

        preferred_extruder_from_override = 0
        for key in ("print_extruder_id", "printer_extruder_id"):
            if key not in profile_process_overrides:
                continue
            try:
                parsed = _extract_float_numbers(profile_process_overrides.get(key), max_items=1)
                if parsed:
                    candidate = int(round(float(parsed[0])))
                    if candidate > 0:
                        preferred_extruder_from_override = candidate
                        break
            except Exception:
                continue

        def _count_hint_items(value: Any) -> int:
            if value is None:
                return 0
            numeric_tokens = _extract_float_numbers(value, max_items=64)
            extruder_ids: set[int] = set()
            for token in numeric_tokens:
                rounded = int(round(float(token)))
                if rounded <= 0:
                    continue
                if abs(float(token) - float(rounded)) > 1e-6:
                    continue
                extruder_ids.add(rounded)
            if extruder_ids:
                return len(extruder_ids)
            if isinstance(value, (list, tuple, set)):
                compact = [item for item in value if str(item or "").strip()]
                return len(compact)
            if isinstance(value, dict):
                best = 0
                for nested in value.values():
                    best = max(best, _count_hint_items(nested))
                return best

            text = str(value or "").strip()
            if not text:
                return 0

            split_tokens = [part.strip() for part in re.split(r"[;,|]", text) if part.strip()]
            if len(split_tokens) > 1:
                return len(split_tokens)

            numeric_tokens = _extract_float_numbers(value, max_items=8)
            if len(numeric_tokens) > 1:
                return len(numeric_tokens)

            return 1

        detected = 0
        for source in (template_settings, override_template_payload, machine_payload):
            if not isinstance(source, dict):
                continue
            count_value = source.get("extruder_count")
            if count_value is None:
                parsed_count = 0
            else:
                try:
                    parsed_count = int(float(str(count_value).strip()))
                except Exception:
                    parsed_count = 0
            if parsed_count > detected:
                detected = parsed_count

            for hint_key in (
                "printer_extruder_id",
                "print_extruder_id",
            ):
                if hint_key not in source:
                    continue
                hint_count = _count_hint_items(source.get(hint_key))
                if hint_count > detected:
                    detected = hint_count

        profile_text = f"{printer_profile} {selected_process_name}".lower()
        if forced_from_override > 0:
            detected = forced_from_override
        elif _slice_printer_uses_dual_nozzle(profile_text):
            # Count extruders, not the number of interchangeable hotends.
            detected = 2
        elif detected <= 1 and any(token in profile_text for token in ("dual", "idex")):
            detected = 2
        elif preferred_extruder_from_override > 0 and detected <= 0:
            detected = 1
        return detected

    detected_extruder_count = _detect_extruder_count()

    def _expand_values_for_extruders(values: list[str]) -> list[str]:
        compact = [str(v or "").strip() for v in values if str(v or "").strip()]
        if not compact:
            return []
        wanted = detected_extruder_count if detected_extruder_count > 0 else len(compact)
        if wanted <= 1:
            return [compact[0]]
        expanded = list(compact)
        while len(expanded) < wanted:
            expanded.append(expanded[-1])
        return expanded[:wanted]

    def _expand_nozzle_volume_values(values: list[str]) -> list[str]:
        canonical_candidates = [_canonical_nozzle_volume_type_value(v) for v in values]
        compact = [str(v or "").strip() for v in canonical_candidates if _is_nozzle_volume_enum_candidate(v)]
        if not compact:
            return []
        wanted = detected_extruder_count if detected_extruder_count > 0 else len(compact)
        if wanted <= 1:
            return [compact[0]]
        expanded = list(compact)
        while len(expanded) < wanted:
            expanded.append(expanded[-1])
        return expanded[:wanted]

    def _guess_nozzle_volume_type_value() -> Optional[str]:
        nozzle_candidates: list[str] = []

        for source in (template_settings, override_template_payload, machine_payload):
            if not isinstance(source, dict):
                continue
            for key in (
                "nozzle_volume_type",
                "default_nozzle_volume_type",
            ):
                if key in source:
                    nozzle_candidates.extend(_extract_text_tokens(source.get(key), max_items=8))

        candidate_values = _expand_nozzle_volume_values(_dedupe_text_values(nozzle_candidates, max_items=8))
        if candidate_values:
            return ",".join(candidate_values)

        fallback_values = ["Standard"]
        if detected_extruder_count > 1:
            fallback_values = ["Standard"] * detected_extruder_count
        return ",".join(fallback_values)

    def _guess_nozzle_diameter_value() -> Optional[str]:
        nozzle_candidates: list[float] = []

        for source in (template_settings, override_template_payload, machine_payload):
            if not isinstance(source, dict):
                continue
            for key in (
                "nozzle_diameter",
                "nozzle_diameters",
                "nozzle_size",
                "nozzle_sizes",
                "nozzle",
            ):
                if key in source:
                    nozzle_candidates.extend(_extract_float_numbers(source.get(key), max_items=8))

        if not nozzle_candidates:
            match = re.search(
                r"(\d+(?:\.\d+)?)\s*nozzle",
                f"{printer_profile} {selected_process_name}",
                flags=re.IGNORECASE,
            )
            if match:
                try:
                    nozzle_candidates.append(float(match.group(1)))
                except Exception:
                    pass

        nozzles = _dedupe_numbers(nozzle_candidates, max_items=8)
        if not nozzles:
            return None

        if detected_extruder_count > 1:
            expanded = list(nozzles)
            while len(expanded) < detected_extruder_count:
                expanded.append(expanded[-1])
            expanded = expanded[:detected_extruder_count]
            return ",".join(f"{value:g}" for value in expanded)

        return f"{nozzles[0]:g}"

    def _compose_user_nozzle_values() -> tuple[list[str], list[str]]:
        diameter_values: list[str] = []
        if normalized_nozzle_left_diameter:
            diameter_values.append(normalized_nozzle_left_diameter)
        if normalized_nozzle_right_diameter:
            diameter_values.append(normalized_nozzle_right_diameter)

        volume_type_values: list[str] = []
        if normalized_nozzle_left_flow:
            volume_type_values.append(_canonical_nozzle_volume_type_value(normalized_nozzle_left_flow))
        if normalized_nozzle_right_flow:
            volume_type_values.append(_canonical_nozzle_volume_type_value(normalized_nozzle_right_flow))

        return _expand_values_for_extruders(diameter_values), _expand_nozzle_volume_values(volume_type_values)

    runtime_compat_changed = False
    machine_runtime_changed = False
    user_nozzle_diameter_values, user_nozzle_flow_values = _compose_user_nozzle_values()

    def _process_settings_container() -> Optional[dict[str, Any]]:
        for container_key in _PROCESS_SETTINGS_CONTAINER_KEYS:
            container = patched_payload.get(container_key)
            if isinstance(container, dict):
                return container
        return None

    def _set_runtime_value(key: str, value: Any) -> None:
        nonlocal runtime_compat_changed
        if value is None:
            return
        if isinstance(value, str) and not value.strip():
            return
        settings_container = _process_settings_container()
        if isinstance(settings_container, dict):
            if key not in settings_container or settings_container.get(key) != value:
                settings_container[key] = value
                runtime_compat_changed = True
            if key in patched_payload and patched_payload.get(key) != value:
                patched_payload[key] = value
                runtime_compat_changed = True
            return
        if patched_payload.get(key) != value:
            patched_payload[key] = value
            runtime_compat_changed = True

    _MACHINE_SETTINGS_CONTAINER_KEYS = (
        *_PROCESS_SETTINGS_CONTAINER_KEYS,
        "machine_settings",
        "printer_settings",
        "machine",
        "printer",
    )

    def _machine_settings_container() -> Optional[dict[str, Any]]:
        if not isinstance(patched_machine_payload, dict):
            return None
        for container_key in _MACHINE_SETTINGS_CONTAINER_KEYS:
            container = patched_machine_payload.get(container_key)
            if isinstance(container, dict):
                return container
        return None

    def _set_machine_runtime_value(key: str, value: Any) -> None:
        nonlocal machine_runtime_changed
        if not isinstance(patched_machine_payload, dict):
            return
        if value is None:
            return
        if isinstance(value, str) and not value.strip():
            return

        settings_container = _machine_settings_container()
        if isinstance(settings_container, dict):
            if key not in settings_container or settings_container.get(key) != value:
                settings_container[key] = value
                machine_runtime_changed = True

        if key not in patched_machine_payload or patched_machine_payload.get(key) != value:
            patched_machine_payload[key] = value
            machine_runtime_changed = True

    def _typed_extruder_count_for_process(desired_count: int) -> Any:
        settings_container = _process_settings_container()
        for source in (settings_container, patched_payload, template_settings, override_template_payload):
            if not isinstance(source, dict) or "extruder_count" not in source:
                continue
            return _coerce_process_override_value_like(source.get("extruder_count"), desired_count)
        return str(max(0, int(desired_count)))

    def _split_csv_tokens(value: Any) -> list[str]:
        text = str(value or "").strip()
        if not text:
            return []
        return [part.strip() for part in re.split(r"[;,|]", text) if part.strip()]

    def _typed_nozzle_volume_type_for_process(desired_values: list[str], preferred_key: str = "") -> Any:
        expanded = _expand_nozzle_volume_values(desired_values)
        if not expanded:
            return ""
        settings_container = _process_settings_container()
        key_order = [preferred_key] if preferred_key else []
        key_order.extend([k for k in ("nozzle_volume_type", "default_nozzle_volume_type") if k not in key_order])
        for source in (settings_container, patched_payload, process_payload, override_template_payload, resolved_payload):
            if not isinstance(source, dict):
                continue
            for key in key_order:
                if key not in source:
                    continue
                existing = source.get(key)
                if isinstance(existing, (list, tuple, set)):
                    return list(expanded)
                if isinstance(existing, str):
                    text = existing.strip()
                    if text.startswith("[") and text.endswith("]"):
                        return list(expanded)
                    return ",".join(expanded)
                return ",".join(expanded)
        if len(expanded) > 1:
            return list(expanded)
        return expanded[0]

    def _typed_nozzle_diameter_for_process(desired_values: list[str], preferred_key: str = "") -> Any:
        expanded = _expand_values_for_extruders(desired_values)
        if not expanded:
            return ""
        settings_container = _process_settings_container()
        key_order = [preferred_key] if preferred_key else []
        key_order.extend([k for k in ("nozzle_diameter", "nozzle_diameters") if k not in key_order])
        for source in (settings_container, patched_payload, process_payload, override_template_payload, resolved_payload):
            if not isinstance(source, dict):
                continue
            for key in key_order:
                if key not in source:
                    continue
                existing = source.get(key)
                if isinstance(existing, (list, tuple, set)):
                    return list(expanded)
                if isinstance(existing, str):
                    text = existing.strip()
                    if text.startswith("[") and text.endswith("]"):
                        return list(expanded)
                    return ",".join(expanded)
                return ",".join(expanded)
        if len(expanded) > 1:
            return list(expanded)
        return expanded[0]

    def _process_has_key(key: str) -> bool:
        settings_container = _process_settings_container()
        if isinstance(settings_container, dict) and key in settings_container:
            return True
        if key in patched_payload:
            return True
        if key in template_settings:
            return True
        return key in override_template_payload

    effective_nozzle_diameter_value = ",".join(user_nozzle_diameter_values) if user_nozzle_diameter_values else ""
    if not effective_nozzle_diameter_value:
        effective_nozzle_diameter_value = _guess_nozzle_diameter_value() or ""

    effective_nozzle_volume_type_value = ",".join(user_nozzle_flow_values) if user_nozzle_flow_values else ""
    if not effective_nozzle_volume_type_value:
        effective_nozzle_volume_type_value = _guess_nozzle_volume_type_value() or ""
    effective_nozzle_diameter_values = _expand_values_for_extruders(_split_csv_tokens(effective_nozzle_diameter_value))
    effective_nozzle_volume_type_values = _expand_nozzle_volume_values(_split_csv_tokens(effective_nozzle_volume_type_value))

    if detected_extruder_count > 0:
        _set_runtime_value("extruder_count", _typed_extruder_count_for_process(detected_extruder_count))

    if effective_nozzle_volume_type_values:
        nozzle_volume_keys = [
            key
            for key in ("nozzle_volume_type", "default_nozzle_volume_type")
            if _process_has_key(key)
        ]
        if not nozzle_volume_keys:
            nozzle_volume_keys = ["nozzle_volume_type"]
        for nozzle_volume_key in nozzle_volume_keys:
            _set_runtime_value(
                nozzle_volume_key,
                _typed_nozzle_volume_type_for_process(effective_nozzle_volume_type_values, preferred_key=nozzle_volume_key),
            )

    for runtime_key in ("different_extruder", "new_printer_name"):
        settings_container = _process_settings_container()
        has_runtime_key = runtime_key in patched_payload or (isinstance(settings_container, dict) and runtime_key in settings_container)
        if has_runtime_key:
            continue
        if runtime_key in template_settings:
            _set_runtime_value(runtime_key, template_settings.get(runtime_key))

    if effective_nozzle_diameter_values:
        nozzle_diameter_keys = [
            key
            for key in ("nozzle_diameter", "nozzle_diameters")
            if _process_has_key(key)
        ]
        if not nozzle_diameter_keys:
            nozzle_diameter_keys = ["nozzle_diameter"]
        for key in nozzle_diameter_keys:
            _set_runtime_value(key, _typed_nozzle_diameter_for_process(effective_nozzle_diameter_values, preferred_key=key))

    distinct_diameters = {v for v in user_nozzle_diameter_values if str(v or "").strip()}
    distinct_flows = {v for v in user_nozzle_flow_values if str(v or "").strip()}
    should_force_different_extruder = len(distinct_diameters) > 1 or len(distinct_flows) > 1
    if should_force_different_extruder:
        if "different_extruder" in patched_payload:
            desired = _profile_bool_setting_value(patched_payload.get("different_extruder"), True)
            _set_runtime_value("different_extruder", desired)
        elif "different_extruder" in template_settings:
            desired = _profile_bool_setting_value(template_settings.get("different_extruder"), True)
            _set_runtime_value("different_extruder", desired)

    changed = False
    if runtime_compat_changed:
        changed = True

    if normalized_mode in {"on", "off"}:
        enabled = normalized_mode == "on"
        enable_keys = (
            "enable_support",
            "support_enable",
            "enable_support_material",
            "support_material",
            "support",
        )
        had_enable_key = False
        for key in enable_keys:
            if key not in patched_payload:
                continue
            had_enable_key = True
            current = patched_payload.get(key)
            next_value = _profile_bool_setting_value(current, enabled)
            if current != next_value:
                patched_payload[key] = next_value
                changed = True
        if not had_enable_key:
            patched_payload["enable_support"] = "1" if enabled else "0"
            changed = True

    if normalized_mode != "off" and normalized_type:
        type_keys = ("support_type", "support_structure")
        found_type = False
        for key in type_keys:
            if key not in patched_payload:
                continue
            found_type = True
            if str(patched_payload.get(key) or "") != normalized_type:
                patched_payload[key] = normalized_type
                changed = True
        if not found_type:
            patched_payload["support_type"] = normalized_type
            changed = True

    if normalized_mode != "off" and normalized_style:
        style_keys = ("support_style",)
        found_style = False
        for key in style_keys:
            if key not in patched_payload:
                continue
            found_style = True
            if str(patched_payload.get(key) or "") != normalized_style:
                patched_payload[key] = normalized_style
                changed = True
        if not found_style:
            patched_payload["support_style"] = normalized_style
            changed = True

    if profile_process_overrides:
        manual_mapping_keys = {
            "filament_map_mode",
            "filament_map",
            "filament_nozzle_map",
            "filament_map_2",
            "filament_volume_map",
            "curr_bed_type",
        }

        def _parse_mapping_tokens(raw_value: Any) -> list[str]:
            if raw_value is None:
                return []
            if isinstance(raw_value, (list, tuple, set)):
                source_items = list(raw_value)
            else:
                text = str(raw_value or "").strip()
                if not text:
                    return []
                split_tokens = [part.strip() for part in re.split(r"[;,|]", text) if part.strip()]
                if len(split_tokens) > 1:
                    source_items = split_tokens
                else:
                    numeric_tokens = _extract_float_numbers(raw_value, max_items=32)
                    source_items = [f"{token:g}" for token in numeric_tokens] if numeric_tokens else [text]

            out_tokens: list[str] = []
            for item in source_items:
                try:
                    parsed = int(round(float(item)))
                except Exception:
                    continue
                out_tokens.append(str(max(0, parsed)))
            return out_tokens

        def _coerce_mapping_values_for_process(existing_value: Any, incoming_value: Any) -> Any:
            tokens = _parse_mapping_tokens(incoming_value)
            if not tokens:
                tokens = ["0"]

            wanted = 1
            if detected_extruder_count > 1:
                wanted = detected_extruder_count

            if isinstance(existing_value, (list, tuple, set)):
                existing_items = [item for item in list(existing_value) if str(item or "").strip()]
                if existing_items:
                    wanted = max(wanted, len(existing_items))
            elif isinstance(existing_value, str):
                existing_text = existing_value.strip()
                if existing_text.startswith("[") and existing_text.endswith("]"):
                    try:
                        parsed_existing = json.loads(existing_text)
                    except Exception:
                        parsed_existing = None
                    if isinstance(parsed_existing, list) and parsed_existing:
                        wanted = max(wanted, len(parsed_existing))
                else:
                    split_existing = [part.strip() for part in re.split(r"[;,|]", existing_text) if part.strip()]
                    if len(split_existing) > 1:
                        wanted = max(wanted, len(split_existing))

            if len(tokens) < wanted:
                tokens.extend([tokens[-1]] * (wanted - len(tokens)))
            elif len(tokens) > wanted:
                tokens = tokens[:wanted]

            if wanted <= 1:
                if isinstance(existing_value, (list, tuple, set)):
                    return [tokens[0]]
                if isinstance(existing_value, str):
                    text = existing_value.strip()
                    if text.startswith("[") and text.endswith("]"):
                        return [tokens[0]]
                if existing_value is None:
                    return [tokens[0]]
                return tokens[0]

            return list(tokens)

        for key, incoming in profile_process_overrides.items():
            # Explicit support switches take precedence over a remembered checkbox.
            if normalized_mode in {"on", "off"} and key in enable_keys:
                continue
            if key in slicer_options.BLOCKED:
                return "", [], "Efterbehandlingsscripts understøttes ikke på serveren."
            if key in slicer_options.OPTIONS:
                ui_key = key
                key, incoming = slicer_options.studio_value(key, incoming)
                if ui_key != key:
                    patched_payload.pop(ui_key, None)
            elif (key not in override_template_payload and key not in manual_mapping_keys
                  and key not in slicer_options.EDITABLE):
                if key in {"print_extruder_id", "printer_extruder_id",
                           "extruder_nozzle_count", "extruder_nozzle_volume_type"}:
                    # Internal nozzle hints are consumed by the mapping/CLI layer.
                    continue
                return "", [], f"Profilen understøtter ikke indstillingen {key}."
            existing = (
                override_template_payload.get(key)
                if key in override_template_payload
                else patched_payload.get(key)
            )
            current_value = patched_payload.get(key)
            if key in {"print_extruder_id", "printer_extruder_id"}:
                parsed_extruder = 0
                try:
                    if isinstance(incoming, (int, float)) and not isinstance(incoming, bool):
                        parsed_extruder = int(round(float(incoming)))
                    else:
                        numbers = _extract_float_numbers(incoming, max_items=1)
                        if numbers:
                            parsed_extruder = int(round(float(numbers[0])))
                except Exception:
                    parsed_extruder = 0
                target_extruder = str(parsed_extruder if parsed_extruder > 0 else 1)
                next_value = _coerce_process_override_value_like(existing, target_extruder)
            elif key in {"filament_map", "filament_nozzle_map", "filament_map_2", "filament_volume_map"}:
                next_value = _coerce_mapping_values_for_process(existing, incoming)
            elif key == "filament_map_mode":
                mode_text = str(incoming or "").strip().lower().replace("_", " ").replace("-", " ")
                if mode_text in {"manual", "manual map"}:
                    next_value = "Manual"
                elif mode_text in {"auto for flush", "autoforflush", "auto flush"}:
                    next_value = "Auto For Flush"
                elif mode_text == "auto":
                    next_value = "Auto"
                else:
                    next_value = str(incoming or "").strip()
            else:
                tokens = slicer_options.PROFILE_TOKENS.get(key, {})
                incoming = tokens.get(str(incoming), incoming)
                kind = slicer_options.RULES.get(key, (None,))[0]
                if kind == "FloatOrPercent":
                    incoming = str(incoming)
                elif kind == "Percent":
                    incoming = str(incoming).removesuffix("%") + "%"
                if existing is None and key in slicer_options.EDITABLE:
                    existing = [""] if slicer_options.REGISTRY[key]["kind"].endswith("s") else ""
                next_value = _coerce_process_override_value_like(existing, incoming)
            if current_value != next_value:
                patched_payload[key] = next_value
                changed = True

    if not changed and not machine_runtime_changed:
        return f"{machine_json};{process_json}", [], ""

    temp_override_files: list[Path] = []
    load_machine = machine_json
    load_process = process_json

    if machine_runtime_changed and isinstance(patched_machine_payload, dict):
        temp_machine = output_gcode.with_suffix(".slice_support_override.machine.json")
        try:
            temp_machine.parent.mkdir(parents=True, exist_ok=True)
            machine_bytes = _normalize_uploaded_profile_json_bytes(patched_machine_payload, "machine")
            temp_machine.write_bytes(machine_bytes)
            temp_override_files.append(temp_machine)
            load_machine = str(temp_machine)
        except Exception as exc:
            for temp_file in temp_override_files:
                try:
                    temp_file.unlink(missing_ok=True)
                except Exception:
                    pass
            return "", [], f"Kunne ikke skrive machine-override profil: {exc}"

    if changed:
        temp_process = output_gcode.with_suffix(".slice_support_override.process.json")
        try:
            temp_process.parent.mkdir(parents=True, exist_ok=True)
            normalized_bytes = _normalize_uploaded_profile_json_bytes(patched_payload, "process")
            temp_process.write_bytes(normalized_bytes)
            temp_override_files.append(temp_process)
            load_process = str(temp_process)
        except Exception as exc:
            for temp_file in temp_override_files:
                try:
                    temp_file.unlink(missing_ok=True)
                except Exception:
                    pass
            return "", [], f"Kunne ikke skrive profile-override profil: {exc}"

    return f"{load_machine};{load_process}", temp_override_files, ""


def _validate_selected_slice_profiles(
    executable: str,
    printer_profile: str,
    print_profile: str,
    filament_profile: str,
    overrides: Optional[dict] = None,
    private: Optional[dict] = None,
) -> str:
    machine_json, process_json, filament_json = _resolve_selected_profile_jsons(
        executable,
        printer_profile,
        print_profile,
        "" if private else filament_profile,
        prefer_uploaded=False,
        auto_pick_when_blank=not bool(private),
    )

    if printer_profile and not machine_json:
        return f'Printerprofil "{printer_profile}" blev ikke fundet.'

    if print_profile and not process_json:
        if printer_profile:
            return f'Printprofil "{print_profile}" findes ikke eller er ikke kompatibel med printer "{printer_profile}".'
        return f'Printprofil "{print_profile}" blev ikke fundet.'

    if not private and filament_profile and not filament_json:
        if printer_profile and print_profile:
            return (
                f'Filamentprofil "{filament_profile}" findes ikke eller er ikke kompatibel med '
                f'printer "{printer_profile}" og printprofil "{print_profile}".'
            )
        if printer_profile:
            return f'Filamentprofil "{filament_profile}" findes ikke eller er ikke kompatibel med printer "{printer_profile}".'
        if print_profile:
            return f'Filamentprofil "{filament_profile}" findes ikke eller er ikke kompatibel med printprofil "{print_profile}".'
        return f'Filamentprofil "{filament_profile}" blev ikke fundet.'

    if overrides and _slice_printer_uses_dual_nozzle(printer_profile):
        side = str(overrides.get("print_extruder_id", ""))
        if side in {"1", "2"}:
            profile = private or (_read_profile_json_payload(Path(filament_json)) if filament_json else {})
            if not slice_materials.printable_mask(profile or {}) & int(side):
                allowed = "højre" if side == "1" else "venstre"
                return f"Filamentprofilen understøtter kun {allowed} ekstruder på denne printer."
    if overrides:
        if not process_json:
            return "Vælg en printprofil for at ændre procesindstillinger."
        resolved, _ = _resolve_effective_process_profile_payload(executable, process_json, machine_json)
        settings, _ = _extract_effective_process_settings_from_payload(resolved)
        allowed = set(settings) | set(slicer_options.OPTIONS) | slicer_options.EDITABLE | {
            "filament_map_mode", "filament_map", "filament_nozzle_map", "filament_map_2",
            "filament_volume_map", "curr_bed_type", "print_extruder_id", "printer_extruder_id",
            "extruder_nozzle_count", "extruder_nozzle_volume_type",
        }
        for key in overrides:
            if key not in allowed:
                return f"Profilen understøtter ikke indstillingen {key}."
    return ""


def _normalize_rotation_degrees(value: Any) -> float:
    try:
        parsed = float(value or 0.0)
    except Exception:
        parsed = 0.0

    if not math.isfinite(parsed):
        return 0.0

    normalized = ((parsed + 180.0) % 360.0) - 180.0
    return round(normalized, 3)


def _normalize_bed_size_mm(value: Any) -> float:
    try:
        parsed = float(value or 0.0)
    except Exception:
        parsed = 0.0

    if not math.isfinite(parsed):
        return 0.0

    parsed = abs(parsed)
    if parsed < 40.0 or parsed > 2000.0:
        return 0.0

    return round(parsed, 3)


def _normalize_lift_mm(value: Any) -> float:
    try:
        parsed = float(value or 0.0)
    except Exception:
        parsed = 0.0

    if not math.isfinite(parsed):
        return 0.0

    if parsed < 0.0:
        parsed = 0.0
    if parsed > 80.0:
        parsed = 80.0

    return round(parsed, 3)


def _normalize_slicer_printer_bed_map(raw: Any) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not isinstance(raw, dict):
        return out

    for name_raw, value in raw.items():
        name = str(name_raw or "").strip()[:200]
        if not name:
            continue

        width_mm = 0.0
        depth_mm = 0.0
        if isinstance(value, dict):
            width_mm = _normalize_bed_size_mm(value.get("width_mm"))
            depth_mm = _normalize_bed_size_mm(value.get("depth_mm"))
        else:
            nums = _extract_float_numbers(value, max_items=2)
            if len(nums) >= 2:
                width_mm = _normalize_bed_size_mm(nums[0])
                depth_mm = _normalize_bed_size_mm(nums[1])

        if width_mm > 0.0 and depth_mm > 0.0:
            entry: dict[str, Any] = {
                "width_mm": float(width_mm),
                "depth_mm": float(depth_mm),
            }
            if isinstance(value, dict):
                manufacturer = str(value.get("manufacturer") or "").strip()[:80]
                model_key = str(value.get("model_key") or "").strip().lower()[:120]
                if manufacturer:
                    entry["manufacturer"] = manufacturer
                if model_key:
                    entry["model_key"] = re.sub(r"[^a-z0-9._-]+", "-", model_key).strip("-")
            out[name] = entry

    return out


def _normalize_slicer_printer_bed_hidden(raw: Any) -> list[str]:
    if not isinstance(raw, (list, tuple, set)):
        return []

    seen: set[str] = set()
    out: list[str] = []
    for value in raw:
        name = str(value or "").strip()[:200]
        if not name or name in seen:
            continue
        seen.add(name)
        out.append(name)

    out.sort(key=lambda v: v.lower())
    return out


def _load_slicer_printer_bed_map() -> dict[str, dict[str, Any]]:
    raw = str(get_setting(SLICER_PRINTER_BED_MAP_SETTING_KEY, "") or "").strip()
    if not raw:
        return {}
    try:
        payload = json.loads(raw)
    except Exception:
        return {}
    return _normalize_slicer_printer_bed_map(payload)


def _save_slicer_printer_bed_map(mapping: Any) -> dict[str, dict[str, Any]]:
    normalized = _normalize_slicer_printer_bed_map(mapping)
    set_setting(
        SLICER_PRINTER_BED_MAP_SETTING_KEY,
        json.dumps(normalized, ensure_ascii=False, sort_keys=True),
    )
    return normalized


def _load_slicer_printer_bed_hidden() -> list[str]:
    raw = str(get_setting(SLICER_PRINTER_BED_HIDDEN_SETTING_KEY, "") or "").strip()
    if not raw:
        return []
    try:
        payload = json.loads(raw)
    except Exception:
        return []
    return _normalize_slicer_printer_bed_hidden(payload)


def _save_slicer_printer_bed_hidden(hidden_names: Any) -> list[str]:
    normalized = _normalize_slicer_printer_bed_hidden(hidden_names)
    set_setting(
        SLICER_PRINTER_BED_HIDDEN_SETTING_KEY,
        json.dumps(normalized, ensure_ascii=False),
    )
    return normalized


def _estimate_mesh_contact_z(mesh: Any, min_z: float, max_z: float) -> float:
    """Estimate a stable Z contact plane and ignore sparse low outliers."""
    contact_min = float(min_z)
    contact_max = float(max_z)
    if not math.isfinite(contact_min) or not math.isfinite(contact_max):
        return contact_min

    span = contact_max - contact_min
    if span <= 1e-9:
        return contact_min

    vertices = getattr(mesh, "vertices", None)
    if vertices is None:
        return contact_min

    try:
        import numpy as np

        values = np.asarray(vertices, dtype=float)
        if values.ndim != 2 or values.shape[1] < 3 or values.shape[0] < 128:
            return contact_min

        z_values = np.asarray(values[:, 2], dtype=float)
        if z_values.size < 128:
            return contact_min

        finite_mask = np.isfinite(z_values)
        if finite_mask is None:
            return contact_min
        z_values = z_values[finite_mask]
        if z_values.size < 128:
            return contact_min

        percentile_01 = float(np.percentile(z_values, 1.0))
        if not math.isfinite(percentile_01):
            return contact_min

        outlier_gap = percentile_01 - contact_min
        outlier_threshold = max(0.35, span * 0.05)
        if outlier_gap > outlier_threshold:
            return percentile_01
    except Exception:
        return contact_min

    return contact_min


def _best_effort_mesh_cleanup(mesh: Any) -> None:
    if mesh is None:
        return
    for method_name in (
        "remove_infinite_values",
        "remove_unreferenced_vertices",
        "remove_degenerate_faces",
        "remove_duplicate_faces",
        "merge_vertices",
    ):
        try:
            method = getattr(mesh, method_name, None)
            if callable(method):
                method()
        except Exception:
            pass
    try:
        import trimesh

        trimesh.repair.fix_normals(mesh, multibody=True)
    except Exception:
        pass


def _slice_debug_mesh_snapshot(mesh_path: Path) -> dict[str, Any]:
    snapshot: dict[str, Any] = {
        "path": str(mesh_path),
        "exists": bool(mesh_path.exists() and mesh_path.is_file()),
    }
    if not snapshot["exists"]:
        return snapshot

    try:
        mesh = _load_mesh_for_thumbnail(mesh_path)
        _best_effort_mesh_cleanup(mesh)
    except Exception as exc:
        snapshot["error"] = str(exc)[:500]
        return snapshot

    try:
        bounds = getattr(mesh, "bounds", None)
        if bounds is not None and len(bounds) == 2:
            mins = [float(v) for v in bounds[0]]
            maxs = [float(v) for v in bounds[1]]
            if len(mins) == 3 and len(maxs) == 3:
                snapshot["bounds_min"] = [round(v, 5) for v in mins]
                snapshot["bounds_max"] = [round(v, 5) for v in maxs]
                extent_x = maxs[0] - mins[0]
                extent_y = maxs[1] - mins[1]
                extent_z = maxs[2] - mins[2]
                snapshot["extents_mm"] = [round(extent_x, 5), round(extent_y, 5), round(extent_z, 5)]
    except Exception:
        pass

    try:
        face_count = int(len(getattr(mesh, "faces", []) or []))
        snapshot["faces"] = face_count
    except Exception:
        pass

    try:
        vertex_count = int(len(getattr(mesh, "vertices", []) or []))
        snapshot["vertices"] = vertex_count
    except Exception:
        pass

    try:
        snapshot["is_watertight"] = bool(getattr(mesh, "is_watertight", False))
    except Exception:
        pass

    try:
        components = mesh.split(only_watertight=False)
        if isinstance(components, (list, tuple)):
            snapshot["components"] = int(len(components))
    except Exception:
        pass

    try:
        volume = float(getattr(mesh, "volume", 0.0))
        if math.isfinite(volume):
            snapshot["volume_mm3"] = round(volume, 5)
    except Exception:
        pass

    return snapshot


def _write_centered_stl_for_slicing(
    input_stl: Path,
    output_stl: Path,
    rotation_x_degrees: float = 0.0,
    rotation_y_degrees: float = 0.0,
    rotation_z_degrees: float = 0.0,
    placement_x_mm: float = 0.0,
    placement_y_mm: float = 0.0,
    placement_z_mm: float = 0.0,
    z_contact_mode: str = "min",
) -> bool:
    if str(input_stl.suffix or "").lower() != ".stl":
        return False

    try:
        mesh = _load_mesh_for_thumbnail(input_stl)
    except Exception:
        return False

    try:
        centered = mesh.copy()
        _best_effort_mesh_cleanup(centered)

        rotation_x = _normalize_rotation_degrees(rotation_x_degrees)
        rotation_y = _normalize_rotation_degrees(rotation_y_degrees)
        rotation_z = _normalize_rotation_degrees(rotation_z_degrees)

        for axis, angle_deg in (("x", rotation_x), ("y", rotation_y), ("z", rotation_z)):
            if abs(angle_deg) < 1e-6:
                continue

            angle = math.radians(angle_deg)
            cos_v = math.cos(angle)
            sin_v = math.sin(angle)

            if axis == "x":
                rotation_matrix = [
                    [1.0, 0.0, 0.0, 0.0],
                    [0.0, cos_v, -sin_v, 0.0],
                    [0.0, sin_v, cos_v, 0.0],
                    [0.0, 0.0, 0.0, 1.0],
                ]
            elif axis == "y":
                rotation_matrix = [
                    [cos_v, 0.0, sin_v, 0.0],
                    [0.0, 1.0, 0.0, 0.0],
                    [-sin_v, 0.0, cos_v, 0.0],
                    [0.0, 0.0, 0.0, 1.0],
                ]
            else:
                rotation_matrix = [
                    [cos_v, -sin_v, 0.0, 0.0],
                    [sin_v, cos_v, 0.0, 0.0],
                    [0.0, 0.0, 1.0, 0.0],
                    [0.0, 0.0, 0.0, 1.0],
                ]

            centered.apply_transform(rotation_matrix)

        bounds = centered.bounds
        if bounds is None or len(bounds) != 2:
            return False

        mins = [float(v) for v in bounds[0]]
        maxs = [float(v) for v in bounds[1]]
        if len(mins) != 3 or len(maxs) != 3:
            return False

        tx = -((mins[0] + maxs[0]) / 2.0)
        ty = -((mins[1] + maxs[1]) / 2.0)
        mode = str(z_contact_mode or "").strip().lower()
        if mode == "robust":
            contact_z = _estimate_mesh_contact_z(centered, mins[2], maxs[2])
        else:
            contact_z = float(mins[2])
        tz = -float(contact_z)

        offset_x = float(placement_x_mm or 0.0)
        offset_y = float(placement_y_mm or 0.0)
        offset_z = float(placement_z_mm or 0.0)
        if not math.isfinite(offset_x):
            offset_x = 0.0
        if not math.isfinite(offset_y):
            offset_y = 0.0
        if not math.isfinite(offset_z):
            offset_z = 0.0
        if offset_z < 0.0:
            offset_z = 0.0

        tx += offset_x
        ty += offset_y
        tz += offset_z

        if (
            abs(tx) < 1e-6
            and abs(ty) < 1e-6
            and abs(tz) < 1e-6
            and abs(rotation_x) < 1e-6
            and abs(rotation_y) < 1e-6
            and abs(rotation_z) < 1e-6
            and abs(offset_x) < 1e-6
            and abs(offset_y) < 1e-6
            and abs(offset_z) < 1e-6
        ):
            return False

        centered.apply_translation([tx, ty, tz])
        _best_effort_mesh_cleanup(centered)

        # Guard against tiny negative precision artifacts after transform.
        try:
            post_bounds = centered.bounds
            if post_bounds is not None and len(post_bounds) == 2:
                post_mins = [float(v) for v in post_bounds[0]]
                if len(post_mins) == 3 and math.isfinite(post_mins[2]) and post_mins[2] < 0.0:
                    centered.apply_translation([0.0, 0.0, -post_mins[2] + 0.02])
        except Exception:
            pass

        output_stl.parent.mkdir(parents=True, exist_ok=True)
        centered.export(str(output_stl))
        return output_stl.exists() and output_stl.is_file() and output_stl.stat().st_size > 0
    except Exception:
        try:
            output_stl.unlink(missing_ok=True)
        except Exception:
            pass
        return False


def _slice_machine_catalog(data, filament_info=None):
    root = data.get("profile_root")
    return slice_materials.catalog(Path(root), data, _read_profile_json_payload, filament_info) if root else {}


def _prepare_plate(body, source, printer, process, filament, overrides, private=None, filament_info=None):
    request_plate = body.get("plate")
    if request_plate is None:
        return None
    if body.get("print_nozzle"):
        raise ValueError("Ved flere filamenter vælges dyser via filamenterne.")
    profiles = _read_bambustudio_profiles()
    catalog = filament_profiles.extend(_slice_machine_catalog(profiles, filament_info),
                                       (filament_profiles.describe(p) for p in (private or {}).values()))
    plan = slice_materials.prepare(request_plate, printer, catalog, filament, process, overrides)
    exe = _resolve_bambustudio_executable()
    machine_path, _, _ = _resolve_selected_profile_jsons(exe, printer, process, "", auto_pick_when_blank=False)
    machine = _read_profile_json_payload(Path(machine_path))
    if not machine:
        raise ValueError("Printerprofilen kunne ikke læses.")
    limits = list(map(int, machine.get("extruder_max_nozzle_count", ["1"])))
    left = _normalize_slice_nozzle_flow(body.get("nozzle_left_flow"))
    right = _normalize_slice_nozzle_flow(body.get("nozzle_right_flow"))
    for i, item in enumerate(plan["rows"]):
        default = left if limits == [1] or item.get("extruder", 1 if i == 0 else 2) == 1 else right
        if len(plan["rows"]) == 1 and plan.get("side") == "right" and len(limits) == 2:
            default = right
        if not request_plate["rows"][i].get("flow"):
            item["flow"] = default or "standard"
        variant = catalog[item["machine"]]
        item["supported_flows"] = variant["flows"]
        available = variant["filament_flows"].get(item["profile"])
        if available and item["flow"] not in available:
            raise ValueError(f'F{i+1} understøtter ikke {slice_materials.flow_name(item["flow"])}.')
    plan.update(printer=printer, process=process)
    slice_materials.routing(plan, machine)
    if not plan["roles"] and "paint" not in plan:
        extra = []
        with closing(get_conn()) as conn:
            layout = plan.get("layout")
            if layout and layout["objects"][0]["file_id"] != source["id"]:
                raise ValueError("Første objekt skal være den aktuelle fil.")
            for item in (layout["objects"] if layout else request_plate["rows"])[1:]:
                fid = item.get("file_id", source["id"])
                if type(fid) is not int or not 0 < fid < 2**63:
                    raise ValueError("Ugyldigt filnummer.")
                row = conn.execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()
                if not row or not user_can_access_file(current_user, row, "upload"):
                    raise ValueError("Vælg en tilgængelig fil for hvert filament.")
                # Copies of a project must use the selected plate's extracted mesh.
                # Never pass the original project or a client-supplied path to Studio.
                if layout and item.get("source_model"):
                    if fid != source["id"] or not str(row["filename"]).lower().endswith(".3mf"):
                        raise ValueError("Vælg en model i det åbne projekt.")
                    path = str(file_disk_path(row).resolve())
                elif fid == source["id"] and str(row["filename"]).lower().endswith(".3mf"):
                    path = None
                elif str(row["filename"]).lower().endswith(".stl"):
                    path = str(file_disk_path(row).resolve())
                else:
                    raise ValueError("Vælg en STL-fil eller en kopi af den valgte plade.")
                if layout:
                    item["path"] = path
                else:
                    extra.append(path)
        plan["extra"] = extra
    return plan


def _prepare_model_parts(parts):
    if not isinstance(parts, list) or not 1 <= len(parts) <= 31:
        raise ValueError("Vælg højst 32 dele pr. plade.")
    resolved = []
    with closing(get_conn()) as conn:
        for item in parts:
            fid = item.get("file_id") if isinstance(item, dict) else None
            if type(fid) is not int or not 0 < fid < 2**63:
                raise ValueError("Ugyldig model på pladen.")
            row = conn.execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()
            if not row or not user_can_access_file(current_user, row, "upload"):
                raise ValueError("Du har ikke adgang til alle dele på pladen.")
            path = file_disk_path(row)
            if (not path.is_file() or path.suffix.lower() not in {".stl", ".3mf"}
                    or path.name.lower().endswith(".gcode.3mf")):
                raise ValueError("Vælg STL- eller 3MF-modeller.")
            plate_no, rotation = item.get("source_plate", 1), item.get("rotation", {})
            if type(plate_no) is not int or plate_no < 1 or not isinstance(rotation, dict):
                raise ValueError("Ugyldig plade eller rotation.")
            angles = [rotation.get(k, 0) for k in "xyz"]
            if any(type(n) not in (int, float) or not -180 <= n <= 180 for n in angles):
                raise ValueError("Ugyldig rotation.")
            model = item.get("source_model")
            if model is not None and (path.suffix.lower() != ".3mf" or type(model) is not int or not 1 <= model <= 32):
                raise ValueError("Ugyldigt modelnummer.")
            resolved.append(dict(path=str(path), geometry=slice_geometry.transform(item.get("geometry", {})),
                                 rotation=angles, source_plate=plate_no, source_model=model))
    return resolved


def _slice_material_plate(executable, plan, settings, source, output, manual=False, bounds=()):
    machine_path = settings.split(";")[0]
    machine = _read_profile_json_payload(Path(machine_path))
    args, _, _ = slice_materials.routing(plan, machine)
    root = _find_bambu_profile_root(executable)
    filaments = []
    for row in plan["rows"]:
        private = getattr(_slice_context, "filaments", {}).get(row["profile"])
        if private:
            filaments.append(private)
            continue
        raw = _pick_profile_json(root / "filament", row["profile"], fallback_first=False)
        if not raw:
            raise ValueError("Filamentprofilen findes ikke længere.")
        filaments.append(_materialize_bambu_cli_profile_json(executable, raw, "filament"))
    inputs = [str(source), *plan.get("extra", [])]
    if plan.get("layout"):
        import slice_objects
        manual = plan["layout"]["manual"]
        bounds = []
        assembly = slice_objects.assembly(plan["layout"], source, output.parent, _extract_printer_bed_size_mm(machine), bounds)
        args.extend(["--load-assemble-list", str(assembly)])
        inputs = []
    if manual and len(plan["rows"]) > 1:
        bed = _extract_printer_bed_size_mm(machine)
        if not bed:
            raise ValueError("Ukendt pladestørrelse.")
        config = {**machine, **_read_profile_json_payload(Path(settings.split(";")[1]))}
        boxes = [(lo[0], hi[0], lo[1], hi[1]) for lo,hi in bounds]
        x, y = slice_project.tower_position(bed, config, boxes)
        args.extend([f"--wipe-tower-x={x:.3f}", f"--wipe-tower-y={y:.3f}"])
    archive = output.with_name("plate.3mf")
    cmd = [executable, "--slice", "1", "--load-settings", settings,
           "--load-filaments", ";".join(filaments), *args, "--arrange", "0" if manual else "1",
           "--export-3mf", str(archive), *inputs]
    proc, details = _run_bambu_with_runtime_fallback(cmd, executable)
    if proc.returncode or not archive.is_file():
        raise ValueError("Bambu Studio kunne ikke slice pladen. " + details[-650:])
    slice_materials.verify(archive, plan, machine, positioned=manual)
    if not _adopt_sliced_3mf_archive(archive, output, source_model_path=source):
        raise ValueError("Ugyldig printfil fra Bambu Studio.")


def _slice_stl_to_gcode(
    input_stl: Path,
    output_gcode: Path,
    printer_profile: str = "",
    print_profile: str = "",
    filament_profile: str = "",
    rotation_x_degrees: float = 0.0,
    rotation_y_degrees: float = 0.0,
    rotation_z_degrees: float = 0.0,
    lift_z_mm: float = 0.0,
    support_mode: str = "auto",
    support_type: str = "",
    support_style: str = "",
    nozzle_left_diameter: str = "",
    nozzle_right_diameter: str = "",
    nozzle_left_flow: str = "",
    nozzle_right_flow: str = "",
    bed_width_mm: float = 0.0,
    bed_depth_mm: float = 0.0,
    process_overrides: Optional[dict[str, Any]] = None,
    allow_support_override_fallback: bool = True,
    force_profile_runtime_compat: bool = False,
    auto_pick_blank_profiles: bool = True,
    debug_trace: Optional[list[dict[str, Any]]] = None,
    z_contact_mode: str = "min",
    preferred_extruder_id_hint: int = 0,
    # Internal guard to avoid recursive legacy-retry loops
    disable_legacy_retry: bool = False,
    plate: Optional[dict] = None,
    geometry: Optional[dict] = None,
) -> None:
    if not input_stl.exists() or not input_stl.is_file():
        raise RuntimeError("STL filen findes ikke på disk")

    if debug_trace is not None:
        try:
            retry_events_count = sum(
                1
                for entry in debug_trace
                if isinstance(entry, dict) and str(entry.get("event") or "").strip() == "retry-start"
            )
            if retry_events_count >= BAMBUSTUDIO_MAX_RETRY_EVENTS:
                raise RuntimeError(
                    f"BambuStudio retry-graense ramt ({BAMBUSTUDIO_MAX_RETRY_EVENTS}). "
                    "Stopper for at undgaa fastkoert loop."
                )
        except RuntimeError:
            raise
        except Exception:
            pass

    executable = _resolve_bambustudio_executable()
    legacy_cmd = [executable]
    _trace: Callable[[str, Optional[dict[str, Any]]], None] = (
        lambda event, data=None: _record_slice_debug_event(debug_trace, event, data)
    )

    effective_config_path = _effective_bambustudio_config_path()
    if effective_config_path:
        config_path = Path(effective_config_path)
        if not config_path.exists() or not config_path.is_file():
            if BAMBUSTUDIO_CONFIG_PATH:
                raise RuntimeError(f"BAMBUSTUDIO_CONFIG_PATH findes ikke: {config_path}")
            raise RuntimeError(f"Slicer config-fil findes ikke: {config_path}")
        legacy_cmd.extend(["--load", str(config_path)])

    printer_profile_value = str(printer_profile or "").strip()
    print_profile_value = str(print_profile or "").strip()
    filament_profile_value = str(filament_profile or "").strip()
    # Always keep transformed meshes snapped to the plate (Z=0 contact).
    # Lifting in Z makes Bambu CLI reject some rotated models as "nothing to be sliced".
    normalized_lift_z = 0.0
    normalized_support_mode = _normalize_slice_support_mode(support_mode)
    normalized_support_type = _normalize_slice_support_type(support_type)
    normalized_support_style = _normalize_slice_support_style(support_style)
    normalized_nozzle_left_diameter = _normalize_slice_nozzle_diameter(nozzle_left_diameter)
    normalized_nozzle_right_diameter = _normalize_slice_nozzle_diameter(nozzle_right_diameter)
    normalized_nozzle_left_flow = _normalize_slice_nozzle_flow(nozzle_left_flow)
    normalized_nozzle_right_flow = _normalize_slice_nozzle_flow(nozzle_right_flow)
    if normalized_nozzle_right_diameter and not normalized_nozzle_left_diameter:
        normalized_nozzle_left_diameter = normalized_nozzle_right_diameter
    if _slice_printer_uses_dual_nozzle(printer_profile) and (normalized_nozzle_left_flow or normalized_nozzle_right_flow):
        normalized_nozzle_left_flow = normalized_nozzle_left_flow or "standard"
        normalized_nozzle_right_flow = normalized_nozzle_right_flow or "standard"
    normalized_process_overrides = _normalize_slice_process_overrides(process_overrides or {})
    if not _slice_printer_uses_dual_nozzle(f"{printer_profile_value} {print_profile_value}"):
        normalized_nozzle_right_diameter = ""
        normalized_nozzle_right_flow = ""
        normalized_process_overrides.pop("print_extruder_id", None)
        normalized_process_overrides.pop("printer_extruder_id", None)
    if not str(normalized_process_overrides.get("curr_bed_type") or "").strip():
        auto_curr_bed_type = _resolve_slice_curr_bed_type_override(
            executable,
            printer_profile_value,
            print_profile_value,
            filament_profile_value,
            auto_pick_when_blank=auto_pick_blank_profiles,
        )
        if auto_curr_bed_type:
            normalized_process_overrides["curr_bed_type"] = auto_curr_bed_type
            _trace(
                "bed-type-override-selected",
                {
                    "curr_bed_type": auto_curr_bed_type,
                    "reason": "cool plate has no printable filament temperature",
                },
            )

    def _build_cli_override_args(overrides: dict[str, Any]) -> list[str]:
        if not isinstance(overrides, dict) or not overrides:
            return []

        # NOTE:
        # This AppRun build does NOT accept arbitrary `--<config_key>` flags.
        # It only accepts specific CLI options, and they use kebab-case.
        # Keep this allow-list strict to avoid "Invalid option --print_extruder_id".
        ordered_mappings: tuple[tuple[str, str], ...] = (
            ("filament_map_mode", "filament-map-mode"),
            ("filament_map", "filament-map"),
            ("filament_nozzle_map", "filament-nozzle-map"),
            ("filament_volume_map", "filament-volume-map"),
            ("extruder_nozzle_count", "extruder-nozzle-count"),
            ("extruder_nozzle_volume_type", "extruder-nozzle-volume-type"),
        )

        def _to_scalar_text(raw: Any) -> str:
            if raw is None:
                return ""
            if isinstance(raw, (list, tuple, set)):
                parts: list[str] = []
                for item in list(raw):
                    item_text = _to_scalar_text(item)
                    if item_text:
                        parts.append(item_text)
                return ",".join(parts)
            if isinstance(raw, bool):
                return "1" if raw else "0"
            if isinstance(raw, int) and not isinstance(raw, bool):
                return str(raw)
            if isinstance(raw, float):
                if not math.isfinite(raw):
                    return ""
                rounded = round(raw, 6)
                if abs(rounded - int(round(rounded))) < 1e-9:
                    return str(int(round(rounded)))
                return f"{rounded:g}"
            return str(raw).strip()

        cli_args: list[str] = []
        for key, cli_name in ordered_mappings:
            if key not in overrides:
                continue
            text = _to_scalar_text(overrides.get(key))
            if not text:
                continue

            if key == "filament_map_mode":
                normalized_mode_text = text.lower().replace("_", " ").replace("-", " ").strip()
                if normalized_mode_text in {"manual", "manual map"}:
                    text = "Manual"
                elif normalized_mode_text in {"nozzle manual", "nozzlemanual"}:
                    text = "Nozzle Manual"
                elif normalized_mode_text in {"auto for flush", "auto flush", "autoforflush"}:
                    text = "Auto For Flush"
                elif normalized_mode_text in {"auto for match", "auto match", "autoformatch"}:
                    text = "Auto For Match"
                elif normalized_mode_text in {"auto for quality", "auto quality", "autoforquality"}:
                    text = "Auto For Quality"
                elif normalized_mode_text == "auto":
                    text = "Auto For Flush"

            if key in {
                "filament_map",
                "filament_nozzle_map",
                "filament_volume_map",
                "extruder_nozzle_count",
                "extruder_nozzle_volume_type",
            }:
                text = text.replace(";", ",").replace("|", ",")

            cli_args.append(f"--{cli_name}={text}")

        return cli_args

    cli_override_args = _build_cli_override_args(normalized_process_overrides)
    slice_plate_target = _resolve_slice_plate_target(normalized_process_overrides)
    resolved_preferred_extruder_id = 0
    try:
        resolved_preferred_extruder_id = int(preferred_extruder_id_hint)
    except Exception:
        resolved_preferred_extruder_id = 0
    for preferred_key in ("print_extruder_id", "printer_extruder_id"):
        if preferred_key not in normalized_process_overrides:
            continue
        try:
            numbers = _extract_float_numbers(normalized_process_overrides.get(preferred_key), max_items=1)
            if numbers:
                parsed_preferred = int(round(float(numbers[0])))
                if parsed_preferred > 0:
                    resolved_preferred_extruder_id = parsed_preferred
                    break
        except Exception:
            continue
    if not plate and slice_materials.has_special_flow(normalized_nozzle_left_flow, normalized_nozzle_right_flow):
        machine_path, _, _ = _resolve_selected_profile_jsons(
            executable, printer_profile_value, print_profile_value, filament_profile_value)
        cli_override_args = slice_materials.single_flow_args(
            _read_profile_json_payload(Path(machine_path)),
            [normalized_nozzle_left_flow, normalized_nozzle_right_flow],
            2 if resolved_preferred_extruder_id == 2 else 1)
    if not plate and getattr(_slice_context, "color", ""):
        cli_override_args.append("--filament-colour=" + _slice_context.color)
    if normalized_support_mode == "off":
        normalized_support_type = ""
        normalized_support_style = ""

    _trace(
        "slice-input-normalized",
        {
            "input_stl": str(input_stl),
            "output_gcode": str(output_gcode),
            "executable": executable,
            "printer_profile": printer_profile_value,
            "print_profile": print_profile_value,
            "filament_profile": filament_profile_value,
            "rotation_x_degrees": rotation_x_degrees,
            "rotation_y_degrees": rotation_y_degrees,
            "rotation_z_degrees": rotation_z_degrees,
            "lift_z_mm": normalized_lift_z,
            "support_mode": normalized_support_mode,
            "support_type": normalized_support_type,
            "support_style": normalized_support_style,
            "nozzle_left_diameter": normalized_nozzle_left_diameter,
            "nozzle_right_diameter": normalized_nozzle_right_diameter,
            "nozzle_left_flow": normalized_nozzle_left_flow,
            "nozzle_right_flow": normalized_nozzle_right_flow,
            "bed_width_mm": bed_width_mm,
            "bed_depth_mm": bed_depth_mm,
            "normalized_bed_width_mm": _normalize_bed_size_mm(bed_width_mm),
            "normalized_bed_depth_mm": _normalize_bed_size_mm(bed_depth_mm),
            "process_overrides_count": len(normalized_process_overrides),
            "cli_override_args": cli_override_args,
            "slice_plate_target": int(slice_plate_target),
            "allow_support_override_fallback": bool(allow_support_override_fallback),
            "force_profile_runtime_compat": bool(force_profile_runtime_compat),
            "auto_pick_blank_profiles": bool(auto_pick_blank_profiles),
            "z_contact_mode": str(z_contact_mode or "min"),
            "preferred_extruder_id_hint": int(resolved_preferred_extruder_id),
            "disable_legacy_retry": bool(disable_legacy_retry),
            "attempt_timeout_sec": int(BAMBUSTUDIO_ATTEMPT_TIMEOUT_SEC),
            "max_retry_events": int(BAMBUSTUDIO_MAX_RETRY_EVENTS),
        },
    )

    if debug_trace is not None:
        try:
            dbg_machine_json, dbg_process_json, dbg_filament_json = _resolve_selected_profile_jsons(
                executable,
                printer_profile_value,
                print_profile_value,
                filament_profile_value,
                prefer_uploaded=False,
                auto_pick_when_blank=auto_pick_blank_profiles,
            )
            _trace(
                "selected-profile-jsons",
                {
                    "machine_json": dbg_machine_json,
                    "process_json": dbg_process_json,
                    "filament_json": dbg_filament_json,
                },
            )
        except Exception as dbg_profile_exc:
            _trace(
                "selected-profile-jsons-error",
                {
                    "error": str(dbg_profile_exc),
                },
            )

    if printer_profile_value:
        legacy_cmd.extend(["--printer-profile", printer_profile_value])
    if print_profile_value:
        legacy_cmd.extend(["--print-profile", print_profile_value])
    if filament_profile_value:
        legacy_cmd.extend(["--filament-profile", filament_profile_value])

    support_load_settings_override = ""
    temp_profile_overrides: list[Path] = []
    # A successful compatibility retry must not silently discard user settings.
    preserve_settings = bool(process_overrides or normalized_support_mode != "auto"
                             or normalized_support_type or normalized_support_style)
    support_override_requested = (
        normalized_support_mode != "auto"
        or bool(normalized_support_type)
        or bool(normalized_support_style)
        or bool(normalized_nozzle_left_diameter)
        or bool(normalized_nozzle_right_diameter)
        or bool(normalized_nozzle_left_flow)
        or bool(normalized_nozzle_right_flow)
        or bool(normalized_process_overrides)
        or bool(force_profile_runtime_compat)
    )
    legacy_allowed = not support_override_requested
    _trace(
        "support-override-check",
        {
            "support_override_requested": bool(support_override_requested),
            "legacy_allowed": bool(legacy_allowed),
        },
    )
    if support_override_requested:
        (
            support_load_settings_override,
            support_override_files,
            support_override_error,
        ) = _build_support_override_load_settings(
            executable,
            output_gcode,
            printer_profile_value,
            print_profile_value,
            filament_profile_value,
            normalized_support_mode,
            normalized_support_type,
            normalized_support_style,
            normalized_process_overrides,
            normalized_nozzle_left_diameter,
            normalized_nozzle_right_diameter,
            normalized_nozzle_left_flow,
            normalized_nozzle_right_flow,
            force_runtime_compat=force_profile_runtime_compat,
        )
        if support_override_files:
            temp_profile_overrides.extend(support_override_files)
            _trace(
                "support-override-payload-snapshot",
                {
                    "profiles": [
                        _slice_debug_profile_snapshot(Path(path))
                        for path in support_override_files
                    ],
                },
            )
        _trace(
            "support-override-built",
            {
                "support_load_settings_override": support_load_settings_override,
                "support_override_files": [str(path) for path in support_override_files],
                "support_override_error": support_override_error,
            },
        )
        if support_override_error:
            raise RuntimeError(f"Support-override fejl: {support_override_error}")

    normalized_bed_width = _normalize_bed_size_mm(bed_width_mm)
    normalized_bed_depth = _normalize_bed_size_mm(bed_depth_mm)
    if normalized_bed_width <= 0.0 or normalized_bed_depth <= 0.0:
        try:
            machine_json, _process_json, _filament_json = _resolve_selected_profile_jsons(
                executable,
                printer_profile_value,
                print_profile_value,
                filament_profile_value,
                prefer_uploaded=False,
            )
            if machine_json:
                payload = _read_profile_json_payload(Path(machine_json))
                detected_bed = _extract_printer_bed_size_mm(payload)
                if detected_bed:
                    if normalized_bed_width <= 0.0:
                        normalized_bed_width = _normalize_bed_size_mm(detected_bed[0])
                    if normalized_bed_depth <= 0.0:
                        normalized_bed_depth = _normalize_bed_size_mm(detected_bed[1])
        except Exception:
            pass

    _trace(
        "bed-size-effective",
        {
            "effective_bed_width_mm": normalized_bed_width,
            "effective_bed_depth_mm": normalized_bed_depth,
        },
    )

    requested_transform = (
        abs(float(rotation_x_degrees or 0.0)) >= 1e-6
        or abs(float(rotation_y_degrees or 0.0)) >= 1e-6
        or abs(float(rotation_z_degrees or 0.0)) >= 1e-6
        or normalized_lift_z > 1e-6
    )

    slice_input_candidates: list[tuple[str, Path]] = []
    temp_slice_inputs: list[Path] = []

    centered_input = output_gcode.with_suffix(".slice_input.centered.stl")
    try:
        if _write_centered_stl_for_slicing(
            input_stl,
            centered_input,
            rotation_x_degrees=rotation_x_degrees,
            rotation_y_degrees=rotation_y_degrees,
            rotation_z_degrees=rotation_z_degrees,
            placement_z_mm=normalized_lift_z,
            z_contact_mode=z_contact_mode,
        ):
            slice_input_candidates.append(("center-origin", centered_input))
            temp_slice_inputs.append(centered_input)
    except Exception:
        pass

    if normalized_bed_width > 0.0 and normalized_bed_depth > 0.0:
        corner_input = output_gcode.with_suffix(".slice_input.corner.stl")
        try:
            if _write_centered_stl_for_slicing(
                input_stl,
                corner_input,
                rotation_x_degrees=rotation_x_degrees,
                rotation_y_degrees=rotation_y_degrees,
                rotation_z_degrees=rotation_z_degrees,
                placement_x_mm=normalized_bed_width / 2.0,
                placement_y_mm=normalized_bed_depth / 2.0,
                placement_z_mm=normalized_lift_z,
                z_contact_mode=z_contact_mode,
            ):
                slice_input_candidates.append(("corner-origin", corner_input))
                temp_slice_inputs.append(corner_input)
        except Exception:
            pass

    transformed_candidates = [label for label, _path in slice_input_candidates if label in {"center-origin", "corner-origin"}]
    if requested_transform:
        if not transformed_candidates:
            raise RuntimeError(
                "Kunne ikke forberede roteret/loeftet STL til slicing. "
                "Proev med lavere rotation/loeft eller upload en STL med korrekt orientering."
            )
    else:
        slice_input_candidates.append(("original", input_stl))

    traced_candidates: list[dict[str, Any]] = []
    for label, path in slice_input_candidates:
        candidate_entry: dict[str, Any] = {
            "label": label,
            "path": str(path),
        }
        if debug_trace is not None:
            candidate_entry["mesh_snapshot"] = _slice_debug_mesh_snapshot(path)
        traced_candidates.append(candidate_entry)

    _trace(
        "slice-input-candidates",
        {
            "requested_transform": bool(requested_transform),
            "candidates": traced_candidates,
        },
    )

    try:
        modern_profile_args = _build_modern_profile_args(
            executable,
            printer_profile_value,
            print_profile_value,
            filament_profile_value,
            prefer_uploaded=False,
            load_settings_override=support_load_settings_override,
            auto_pick_when_blank=auto_pick_blank_profiles,
            process_overrides=normalized_process_overrides,
            preferred_extruder_id_hint=resolved_preferred_extruder_id,
        )
        modern_base = [executable, "--slice", str(int(slice_plate_target)), *modern_profile_args, *cli_override_args]
        if geometry:
            settings = modern_profile_args[modern_profile_args.index("--load-settings") + 1]
            machine = _read_profile_json_payload(Path(settings.split(";")[0]))
            # Keep even a centred painted model on the physical plate. The
            # Studio CLI otherwise auto-arranges this input 3MF and moves its
            # purge tower outside the area shared by the two extruders.
            manual = bool((plate and "paint" in plate) or geometry["x"] or geometry["y"] or geometry.get("parts")
                          or geometry.get("edits") or geometry.get("z"))
            bed = _extract_printer_bed_size_mm(machine) if manual else None
            if manual and not bed:
                raise ValueError("Ukendt pladestørrelse.")
            model = slice_geometry.load(input_stl)
            slice_geometry.arrange(model, geometry, (rotation_x_degrees, rotation_y_degrees, rotation_z_degrees), bed)
            if geometry.get("parts"):
                model = slice_geometry.combine_parts(model, geometry["parts"], bed)
            if model.bounds[0, 2] > .001:
                raise ValueError("Hele modellen svæver. Flyt mindst én del ned på pladen før slicing.")
            if plate and "paint" in plate:
                prepared = output_gcode.with_name("paint.3mf")
                slice_geometry.painted_project(model, plate["paint"], len(plate["rows"]), prepared,
                                               plate.get("part_paint", ()))
            else:
                prepared = output_gcode.with_name("placed.stl")
                model.export(prepared)
            if plate:
                bounds = model.metadata.get("part_bounds", [model.bounds])
                _slice_material_plate(executable, plate, settings, prepared, output_gcode, manual, bounds)
            else:
                archive = output_gcode.with_name("plate.3mf")
                cmd = [*modern_base, "--arrange", "0" if manual else "1", "--export-3mf", str(archive), str(prepared)]
                proc, details = _run_bambu_with_runtime_fallback(cmd, executable)
                if proc.returncode or not _adopt_sliced_3mf_archive(archive, output_gcode, source_model_path=prepared):
                    raise ValueError("Bambu Studio afviste placeringen. " + details[-480:])
            return
        if plate:
            settings = modern_profile_args[modern_profile_args.index("--load-settings") + 1]
            source = slice_input_candidates[0][1] if requested_transform else input_stl
            _slice_material_plate(executable, plate, settings, source, output_gcode)
            return

        fallback_profile_args = _build_modern_profile_args(
            executable,
            printer_profile_value,
            print_profile_value,
            filament_profile_value,
            prefer_uploaded=False,
            load_settings_override=support_load_settings_override,
            auto_pick_when_blank=auto_pick_blank_profiles,
            process_overrides=normalized_process_overrides,
            preferred_extruder_id_hint=resolved_preferred_extruder_id,
        )
        fallback_base = [executable, "--slice", str(int(slice_plate_target)), *fallback_profile_args, *cli_override_args]
        _trace(
            "profile-args-built",
            {
                "modern_profile_args": modern_profile_args,
                "fallback_profile_args": fallback_profile_args,
                "cli_override_args": cli_override_args,
                "fallback_enabled": bool(
                    BAMBUSTUDIO_ALLOW_PROFILE_FALLBACK and fallback_profile_args != modern_profile_args
                ),
            },
        )

        prefer_sliced_3mf = _is_bambu_sliced_3mf_path(output_gcode)
        temp_3mf = output_gcode if prefer_sliced_3mf else output_gcode.with_suffix(".gcode.3mf")
        direct_gcode_dir = output_gcode.parent / f"{output_gcode.stem}.slice-output"
        enable_modern_underscore_variant = True

        def _adopt_direct_gcode_output() -> bool:
            if not direct_gcode_dir.exists() or not direct_gcode_dir.is_dir():
                return False
            try:
                candidates = [
                    path
                    for path in direct_gcode_dir.rglob("*.gcode")
                    if path.is_file() and path.stat().st_size > 0
                ]
            except Exception:
                candidates = []
            if not candidates:
                return False

            def _gcode_sort_key(path: Path) -> tuple[int, int, str]:
                name = path.name.lower()
                preferred = 0 if name == "plate_1.gcode" else 1
                try:
                    size_rank = -int(path.stat().st_size)
                except Exception:
                    size_rank = 0
                return (preferred, size_rank, name)

            selected = sorted(candidates, key=_gcode_sort_key)[0]
            output_gcode.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(selected, output_gcode)
            return output_gcode.exists() and output_gcode.is_file() and output_gcode.stat().st_size > 0

        def _build_attempts(slice_input_path: Path) -> list[tuple[str, list[str], str]]:
            attempts: list[tuple[str, list[str], str]] = []

            attempts.extend(
                [
                    (
                        "modern-3mf-hyphen",
                        [*modern_base, "--export-3mf", str(temp_3mf), str(slice_input_path)],
                        "3mf",
                    ),
                    (
                        "modern-3mf-outputdir-hyphen",
                        [
                            *modern_base,
                            "--outputdir",
                            str(temp_3mf.parent),
                            "--export-3mf",
                            temp_3mf.name,
                            str(slice_input_path),
                        ],
                        "3mf",
                    ),
                ]
            )
            if enable_modern_underscore_variant:
                attempts.append(
                    (
                        "modern-3mf-underscore",
                        [*modern_base, "--export_3mf", str(temp_3mf), str(slice_input_path)],
                        "3mf",
                    )
                )

            if BAMBUSTUDIO_ALLOW_PROFILE_FALLBACK and fallback_profile_args != modern_profile_args:
                attempts.extend(
                    [
                        (
                            "modern-fallback-3mf-hyphen",
                            [*fallback_base, "--export-3mf", str(temp_3mf), str(slice_input_path)],
                            "3mf",
                        ),
                        (
                            "modern-fallback-3mf-outputdir-hyphen",
                            [
                                *fallback_base,
                                "--outputdir",
                                str(temp_3mf.parent),
                                "--export-3mf",
                                temp_3mf.name,
                                str(slice_input_path),
                            ],
                            "3mf",
                        ),
                    ]
                )

            if not prefer_sliced_3mf:
                if legacy_allowed:
                    attempts.extend(
                        [
                            (
                                "legacy-hyphen",
                                [*legacy_cmd, "--export-gcode", "--output", str(output_gcode), str(slice_input_path)],
                                "gcode",
                            ),
                            (
                                "legacy-underscore",
                                [*legacy_cmd, "--export_gcode", "--output", str(output_gcode), str(slice_input_path)],
                                "gcode",
                            ),
                        ]
                    )
                attempts.append(
                    (
                        "modern-gcode-outputdir",
                        [*modern_base, "--outputdir", str(direct_gcode_dir), str(slice_input_path)],
                        "gcode-dir",
                    )
                )

            return attempts

        errors: list[str] = []
        has_shared_lib_error = False
        attempted_corner_origin = any(label == "corner-origin" for label, _path in slice_input_candidates)

        for candidate_label, candidate_input in slice_input_candidates:
            attempts = _build_attempts(candidate_input)
            _trace(
                "attempt-batch",
                {
                    "candidate_label": candidate_label,
                    "candidate_input": str(candidate_input),
                    "attempts": [
                        {
                            "label": attempt_label,
                            "mode": attempt_mode,
                            "cmd": attempt_cmd,
                        }
                        for attempt_label, attempt_cmd, attempt_mode in attempts
                    ],
                },
            )
            for label, cmd, mode in attempts:
                try:
                    output_gcode.unlink(missing_ok=True)
                    temp_3mf.unlink(missing_ok=True)
                    shutil.rmtree(direct_gcode_dir, ignore_errors=True)
                except Exception:
                    pass
                if mode == "gcode-dir":
                    try:
                        direct_gcode_dir.mkdir(parents=True, exist_ok=True)
                    except Exception:
                        pass

                _trace(
                    "attempt-start",
                    {
                        "candidate_label": candidate_label,
                        "attempt_label": label,
                        "mode": mode,
                        "cmd": cmd,
                    },
                )
                proc, details = _run_bambu_with_runtime_fallback(cmd, executable)
                details = details.strip()
                _trace(
                    "attempt-result",
                    {
                        "candidate_label": candidate_label,
                        "attempt_label": label,
                        "mode": mode,
                        "returncode": int(proc.returncode),
                        "details": details,
                    },
                )

                if proc.returncode != 0:
                    details_lower = details.lower()
                    if "param values in 3mf/config error" in details_lower or "invalid value " in details_lower:
                        raise ValueError(f"Bambu Studio afviste indstillingerne: {details[:500]}")
                    legacy_profile_option_unsupported = (
                        label.startswith("legacy-")
                        and any(
                            token in details_lower
                            for token in (
                                "invalid option --printer-profile",
                                "invalid option --printer_profile",
                                "invalid option --print-profile",
                                "invalid option --print_profile",
                                "invalid option --filament-profile",
                                "invalid option --filament_profile",
                            )
                        )
                    )
                    if legacy_profile_option_unsupported:
                        _trace(
                            "legacy-profile-option-unsupported",
                            {
                                "candidate_label": candidate_label,
                                "attempt_label": label,
                                "details": details,
                            },
                        )
                        continue
                    modern_underscore_unsupported = (
                        label == "modern-3mf-underscore"
                        and "invalid option --export_3mf" in details_lower
                    )
                    if modern_underscore_unsupported:
                        enable_modern_underscore_variant = False
                        _trace(
                            "modern-underscore-option-unsupported",
                            {
                                "candidate_label": candidate_label,
                                "attempt_label": label,
                                "details": details,
                            },
                        )
                        continue
                    if "libsoup2 symbols detected" in details_lower and "libsoup3" in details_lower:
                        raise RuntimeError(
                            "BambuStudio libsoup-mismatch: libsoup2 og libsoup3 er loaded samtidigt i samme proces. "
                            "Genbyg image med seneste Dockerfile (matcher WebKit/JSC + libsoup automatisk)."
                        )
                    errors.append(f"{candidate_label}/{label} (rc={int(proc.returncode)}): {details[:350]}")
                    if "error while loading shared libraries" in details_lower:
                        has_shared_lib_error = True
                        break
                    continue

                if mode == "gcode":
                    if output_gcode.exists() and output_gcode.is_file() and output_gcode.stat().st_size > 0:
                        _trace(
                            "slice-success",
                            {
                                "source": f"{candidate_label}/{label}",
                                "mode": mode,
                                "output_gcode": str(output_gcode),
                                "output_bytes": int(output_gcode.stat().st_size),
                            },
                        )
                        return
                    errors.append(f"{candidate_label}/{label}: kommandoen kørte men lavede ingen G-code output")
                    continue

                if mode == "gcode-dir":
                    if _adopt_direct_gcode_output():
                        _trace(
                            "slice-success",
                            {
                                "source": f"{candidate_label}/{label}",
                                "mode": mode,
                                "output_gcode": str(output_gcode),
                                "output_bytes": int(output_gcode.stat().st_size),
                                "outputdir": str(direct_gcode_dir),
                            },
                        )
                        return
                    errors.append(f"{candidate_label}/{label}: kommandoen kørte men lavede ingen G-code i outputdir")
                    continue

                accepted_3mf = (
                    _adopt_sliced_3mf_archive(
                        temp_3mf,
                        output_gcode,
                        source_model_path=candidate_input,
                    )
                    if prefer_sliced_3mf
                    else _extract_gcode_from_3mf_archive(temp_3mf, output_gcode)
                )
                if accepted_3mf:
                    if not prefer_sliced_3mf:
                        try:
                            temp_3mf.unlink(missing_ok=True)
                        except Exception:
                            pass
                    _trace(
                        "slice-success",
                        {
                            "source": f"{candidate_label}/{label}",
                            "mode": mode,
                            "output_file": str(output_gcode),
                            "output_bytes": int(output_gcode.stat().st_size) if output_gcode.exists() else 0,
                            "source_3mf": str(temp_3mf),
                        },
                    )
                    return

                if temp_3mf.exists() and temp_3mf.is_file() and temp_3mf.stat().st_size > 0:
                    errors.append(f"{candidate_label}/{label}: 3MF blev lavet men indeholdt ingen embedded G-code")
                else:
                    errors.append(f"{candidate_label}/{label}: kommandoen kørte men lavede ingen 3MF output")

            if has_shared_lib_error:
                break

        if errors:
            guidance = ""
            errors_lower = [err.lower() for err in errors]
            has_nozzle_setup_error = any(
                ("nozzle_volume_type not found" in err)
                or (
                    ("setup params error" in err)
                    and ("invalid option --export_3mf" not in err)
                )
                for err in errors_lower
            )
            has_filament_mapping_error = any(
                ("some filaments can not be mapped under auto mode for multi extruder printer" in err)
                or ("some filaments can not be mapped under manual mode for multi extruder printer" in err)
                or ("cannot be mapped to correct extruders for multi-extruder printer" in err)
                or (("can not be printed on extruder" in err) and ("multi extruder printer" in err))
                for err in errors_lower
            )
            has_process_compat_error = any(
                ("process not compatible with printer" in err)
                for err in errors_lower
            )
            has_sigsegv_error = any(
                ("rc=-11" in err)
                or ("segmentation fault" in err)
                or ("signal 11" in err)
                for err in errors_lower
            )
            profile_text_for_mapping = f"{printer_profile_value} {print_profile_value}".lower()
            fixed_dual = _slice_printer_uses_dual_nozzle(profile_text_for_mapping)
            is_multi_extruder_profile = any(token in profile_text_for_mapping for token in ("h2d", "h2c", "x2d", "dual", "idex"))

            # Some Bambu multi-extruder builds reject explicit nozzle overrides
            # with setup/nozzle errors; retry once without explicit nozzle values.
            should_retry_without_support_override = (
                allow_support_override_fallback
                and bool(support_load_settings_override)
                and (has_nozzle_setup_error or has_filament_mapping_error or has_sigsegv_error)
            )
            if should_retry_without_support_override and not preserve_settings:
                _trace(
                    "retry-start",
                    {
                        "strategy": "without-support-override",
                        "reason": "nozzle/setup params error with support override",
                    },
                )
                try:
                    _slice_stl_to_gcode(
                        input_stl,
                        output_gcode,
                        printer_profile=printer_profile_value,
                        print_profile=print_profile_value,
                        filament_profile=filament_profile_value,
                        rotation_x_degrees=rotation_x_degrees,
                        rotation_y_degrees=rotation_y_degrees,
                        rotation_z_degrees=rotation_z_degrees,
                        lift_z_mm=normalized_lift_z,
                        support_mode=normalized_support_mode,
                        support_type=normalized_support_type,
                        support_style=normalized_support_style,
                        nozzle_left_diameter="",
                        nozzle_right_diameter="",
                        nozzle_left_flow="",
                        nozzle_right_flow="",
                        bed_width_mm=normalized_bed_width,
                        bed_depth_mm=normalized_bed_depth,
                        # True "without-support-override" retry: clear process
                        # runtime overrides so no temporary override process JSON
                        # is materialized in this attempt.
                        process_overrides={},
                        allow_support_override_fallback=False,
                        force_profile_runtime_compat=force_profile_runtime_compat,
                        auto_pick_blank_profiles=auto_pick_blank_profiles,
                        debug_trace=debug_trace,
                        preferred_extruder_id_hint=resolved_preferred_extruder_id,
                        z_contact_mode=z_contact_mode,
                    )
                    _trace("retry-success", {"strategy": "without-support-override"})
                    return
                except Exception as retry_exc:
                    retry_text = str(retry_exc)
                    _trace(
                        "retry-failed",
                        {
                            "strategy": "without-support-override",
                            "error": retry_text,
                        },
                    )
                    errors.append(f"support-override-fallback: {retry_text[:350]}")

                    # Final compatibility fallback for H2D-style nozzle/profile mismatches:
                    # retry with auto process selection (empty print profile).
                    if print_profile_value and "nozzle_volume_type not found" in retry_text.lower():
                        _trace(
                            "retry-start",
                            {
                                "strategy": "auto-process-after-support-fallback",
                                "reason": "nozzle_volume_type not found after support fallback",
                            },
                        )
                        try:
                            _slice_stl_to_gcode(
                                input_stl,
                                output_gcode,
                                printer_profile=printer_profile_value,
                                print_profile="",
                                filament_profile=filament_profile_value,
                                rotation_x_degrees=rotation_x_degrees,
                                rotation_y_degrees=rotation_y_degrees,
                                rotation_z_degrees=rotation_z_degrees,
                                lift_z_mm=normalized_lift_z,
                                support_mode=normalized_support_mode,
                                support_type=normalized_support_type,
                                support_style=normalized_support_style,
                                nozzle_left_diameter="",
                                nozzle_right_diameter="",
                                nozzle_left_flow="",
                                nozzle_right_flow="",
                                bed_width_mm=normalized_bed_width,
                                bed_depth_mm=normalized_bed_depth,
                                process_overrides=normalized_process_overrides,
                                allow_support_override_fallback=False,
                                force_profile_runtime_compat=force_profile_runtime_compat,
                                auto_pick_blank_profiles=False,
                                debug_trace=debug_trace,
                                preferred_extruder_id_hint=resolved_preferred_extruder_id,
                                z_contact_mode=z_contact_mode,
                            )
                            _trace("retry-success", {"strategy": "auto-process-after-support-fallback"})
                            return
                        except Exception as retry2_exc:
                            _trace(
                                "retry-failed",
                                {
                                    "strategy": "auto-process-after-support-fallback",
                                    "error": str(retry2_exc),
                                },
                            )
                            errors.append(f"process-auto-fallback: {str(retry2_exc)[:350]}")

            # If explicit process+filament segfaults, retry with explicit process
            # but no runtime overrides/support/nozzle injections.
            should_retry_explicit_process_plain = (
                allow_support_override_fallback
                and has_sigsegv_error
                and bool(print_profile_value)
            )
            if should_retry_explicit_process_plain and not preserve_settings:
                _trace(
                    "retry-start",
                    {
                        "strategy": "explicit-process-plain",
                        "reason": "segfault with runtime override payload; retry plain process profile",
                    },
                )
                try:
                    _slice_stl_to_gcode(
                        input_stl,
                        output_gcode,
                        printer_profile=printer_profile_value,
                        print_profile=print_profile_value,
                        filament_profile=filament_profile_value,
                        rotation_x_degrees=rotation_x_degrees,
                        rotation_y_degrees=rotation_y_degrees,
                        rotation_z_degrees=rotation_z_degrees,
                        lift_z_mm=normalized_lift_z,
                        support_mode="auto",
                        support_type="",
                        support_style="",
                        nozzle_left_diameter="",
                        nozzle_right_diameter="",
                        nozzle_left_flow="",
                        nozzle_right_flow="",
                        bed_width_mm=normalized_bed_width,
                        bed_depth_mm=normalized_bed_depth,
                        process_overrides={},
                        allow_support_override_fallback=False,
                        force_profile_runtime_compat=False,
                        auto_pick_blank_profiles=auto_pick_blank_profiles,
                        debug_trace=debug_trace,
                        preferred_extruder_id_hint=resolved_preferred_extruder_id,
                        z_contact_mode=z_contact_mode,
                    )
                    _trace("retry-success", {"strategy": "explicit-process-plain"})
                    return
                except Exception as explicit_plain_exc:
                    explicit_plain_text = str(explicit_plain_exc)
                    _trace(
                        "retry-failed",
                        {
                            "strategy": "explicit-process-plain",
                            "error": explicit_plain_text,
                        },
                    )
                    errors.append(f"explicit-process-plain-fallback: {explicit_plain_text[:350]}")

            # Explicit manual-map retry for multi-extruder filament mapping errors.
            # Keep one active filament slot and map it to a specific H2D/IDEX
            # extruder. If the preferred side is outside Bambu's per-extruder
            # printable area, try the opposite side before falling back further.
            should_retry_manual_filament_map = (
                allow_support_override_fallback
                and has_filament_mapping_error
                and bool(filament_profile_value)
                and bool(print_profile_value)
                and is_multi_extruder_profile
                and resolved_preferred_extruder_id > 0
            )
            if should_retry_manual_filament_map:
                preferred_index = max(1, int(resolved_preferred_extruder_id))
                manual_extruder_plans: list[tuple[str, int]] = []
                for strategy, extruder_id in (
                    ("manual-filament-map", preferred_index),
                    ("manual-filament-map-alt", 2 if preferred_index == 1 else 1),
                ):
                    if extruder_id < 1 or extruder_id > 2:
                        continue
                    if any(existing_id == extruder_id for _existing_strategy, existing_id in manual_extruder_plans):
                        continue
                    manual_extruder_plans.append((strategy, extruder_id))

                for strategy, map_extruder_id in manual_extruder_plans:
                    manual_map_overrides = dict(normalized_process_overrides)
                    manual_map_overrides.pop("extruder_count", None)
                    manual_map_overrides["print_extruder_id"] = map_extruder_id
                    manual_map_overrides["printer_extruder_id"] = map_extruder_id
                    # Force manual mapping path in Bambu CLI (avoids auto-map rejection).
                    manual_map_overrides["filament_map_mode"] = "Manual"
                    manual_map_overrides["filament_map"] = str(map_extruder_id)
                    manual_map_overrides["filament_nozzle_map"] = str(max(0, map_extruder_id - 1))
                    manual_map_overrides["filament_volume_map"] = "0"
                    _trace(
                        "retry-start",
                        {
                            "strategy": strategy,
                            "reason": "auto mode mapping failed for multi-extruder profile",
                            "preferred_extruder_id": preferred_index,
                            "mapped_extruder_id": map_extruder_id,
                        },
                    )
                    try:
                        _slice_stl_to_gcode(
                            input_stl,
                            output_gcode,
                            printer_profile=printer_profile_value,
                            print_profile=print_profile_value,
                            filament_profile=filament_profile_value,
                            rotation_x_degrees=rotation_x_degrees,
                            rotation_y_degrees=rotation_y_degrees,
                            rotation_z_degrees=rotation_z_degrees,
                            lift_z_mm=normalized_lift_z,
                            support_mode=normalized_support_mode,
                            support_type=normalized_support_type,
                            support_style=normalized_support_style,
                            nozzle_left_diameter=normalized_nozzle_left_diameter,
                            nozzle_right_diameter=normalized_nozzle_right_diameter,
                            nozzle_left_flow=normalized_nozzle_left_flow,
                            nozzle_right_flow=normalized_nozzle_right_flow,
                            bed_width_mm=normalized_bed_width,
                            bed_depth_mm=normalized_bed_depth,
                            process_overrides=manual_map_overrides,
                            allow_support_override_fallback=False,
                            force_profile_runtime_compat=True,
                            auto_pick_blank_profiles=auto_pick_blank_profiles,
                            debug_trace=debug_trace,
                            preferred_extruder_id_hint=map_extruder_id,
                            z_contact_mode=z_contact_mode,
                        )
                        _trace("retry-success", {"strategy": strategy})
                        return
                    except Exception as manual_map_exc:
                        manual_map_text = str(manual_map_exc)
                        _trace(
                            "retry-failed",
                            {
                                "strategy": strategy,
                                "error": manual_map_text,
                            },
                        )
                        errors.append(f"{strategy}-fallback: {manual_map_text[:350]}")

            should_retry_single_extruder_direct = (
                allow_support_override_fallback
                and
                has_filament_mapping_error
                and bool(filament_profile_value)
                and bool(print_profile_value)
                and not fixed_dual
            )
            if should_retry_single_extruder_direct:
                forced_single_overrides = dict(normalized_process_overrides)
                forced_single_overrides["extruder_count"] = 1
                forced_single_overrides["print_extruder_id"] = 1
                forced_single_overrides["printer_extruder_id"] = 1
                _trace(
                    "retry-start",
                    {
                        "strategy": "single-extruder-direct",
                        "reason": "filament auto-mapping failed for multi-extruder – force single extruder",
                    },
                )
                try:
                    _slice_stl_to_gcode(
                        input_stl,
                        output_gcode,
                        printer_profile=printer_profile_value,
                        print_profile=print_profile_value,
                        filament_profile=filament_profile_value,
                        rotation_x_degrees=rotation_x_degrees,
                        rotation_y_degrees=rotation_y_degrees,
                        rotation_z_degrees=rotation_z_degrees,
                        lift_z_mm=normalized_lift_z,
                        support_mode=normalized_support_mode,
                        support_type=normalized_support_type,
                        support_style=normalized_support_style,
                        nozzle_left_diameter=normalized_nozzle_left_diameter,
                        nozzle_right_diameter="",
                        nozzle_left_flow=normalized_nozzle_left_flow,
                        nozzle_right_flow="",
                        bed_width_mm=normalized_bed_width,
                        bed_depth_mm=normalized_bed_depth,
                        process_overrides=forced_single_overrides,
                        allow_support_override_fallback=False,
                        force_profile_runtime_compat=True,
                        auto_pick_blank_profiles=auto_pick_blank_profiles,
                        debug_trace=debug_trace,
                        preferred_extruder_id_hint=resolved_preferred_extruder_id,
                        z_contact_mode=z_contact_mode,
                    )
                    _trace("retry-success", {"strategy": "single-extruder-direct"})
                    return
                except Exception as single_direct_exc:
                    _trace(
                        "retry-failed",
                        {
                            "strategy": "single-extruder-direct",
                            "error": str(single_direct_exc),
                        },
                    )
                    errors.append(f"single-extruder-direct-fallback: {str(single_direct_exc)[:350]}")

            # If no explicit support/nozzle override file was used, force one
            # compatibility retry for H2D/multi-extruder process payloads so
            # runtime keys (e.g. nozzle_volume_type) get materialized.
            should_retry_with_forced_compat_override = (
                allow_support_override_fallback
                and has_nozzle_setup_error
                and not bool(support_load_settings_override)
                and not bool(force_profile_runtime_compat)
                and bool(print_profile_value)
            )
            if should_retry_with_forced_compat_override:
                _trace(
                    "retry-start",
                    {
                        "strategy": "forced-runtime-compat-override",
                        "reason": "nozzle/setup params error without support override",
                    },
                )
                try:
                    _slice_stl_to_gcode(
                        input_stl,
                        output_gcode,
                        printer_profile=printer_profile_value,
                        print_profile=print_profile_value,
                        filament_profile=filament_profile_value,
                        rotation_x_degrees=rotation_x_degrees,
                        rotation_y_degrees=rotation_y_degrees,
                        rotation_z_degrees=rotation_z_degrees,
                        lift_z_mm=normalized_lift_z,
                        support_mode=normalized_support_mode,
                        support_type=normalized_support_type,
                        support_style=normalized_support_style,
                        nozzle_left_diameter=normalized_nozzle_left_diameter,
                        nozzle_right_diameter=normalized_nozzle_right_diameter,
                        nozzle_left_flow=normalized_nozzle_left_flow,
                        nozzle_right_flow=normalized_nozzle_right_flow,
                        bed_width_mm=normalized_bed_width,
                        bed_depth_mm=normalized_bed_depth,
                        process_overrides=normalized_process_overrides,
                        allow_support_override_fallback=False,
                        force_profile_runtime_compat=True,
                        auto_pick_blank_profiles=auto_pick_blank_profiles,
                        debug_trace=debug_trace,
                        preferred_extruder_id_hint=resolved_preferred_extruder_id,
                        z_contact_mode=z_contact_mode,
                    )
                    _trace("retry-success", {"strategy": "forced-runtime-compat-override"})
                    return
                except Exception as retry_force_compat_exc:
                    _trace(
                        "retry-failed",
                        {
                            "strategy": "forced-runtime-compat-override",
                            "error": str(retry_force_compat_exc),
                        },
                    )
                    errors.append(f"compat-runtime-override-fallback: {str(retry_force_compat_exc)[:350]}")

            # Compatibility fallback even when no explicit support/nozzle override
            # file was provided. Some H2D profile combos still fail with
            # nozzle_volume_type/setup-params errors unless process is auto-selected.
            should_retry_process_auto = (
                allow_support_override_fallback
                and (has_nozzle_setup_error or has_filament_mapping_error or has_sigsegv_error)
                and bool(print_profile_value)
            )
            if should_retry_process_auto and not preserve_settings:
                _trace(
                    "retry-start",
                    {
                        "strategy": "auto-process-direct",
                        "reason": "nozzle/setup params error with explicit process profile",
                    },
                )
                try:
                    _slice_stl_to_gcode(
                        input_stl,
                        output_gcode,
                        printer_profile=printer_profile_value,
                        print_profile="",
                        filament_profile=filament_profile_value,
                        rotation_x_degrees=rotation_x_degrees,
                        rotation_y_degrees=rotation_y_degrees,
                        rotation_z_degrees=rotation_z_degrees,
                        lift_z_mm=normalized_lift_z,
                        support_mode=normalized_support_mode,
                        support_type=normalized_support_type,
                        support_style=normalized_support_style,
                        nozzle_left_diameter="",
                        nozzle_right_diameter="",
                        nozzle_left_flow="",
                        nozzle_right_flow="",
                        bed_width_mm=normalized_bed_width,
                        bed_depth_mm=normalized_bed_depth,
                        process_overrides={},
                        allow_support_override_fallback=False,
                        auto_pick_blank_profiles=False,
                        debug_trace=debug_trace,
                        preferred_extruder_id_hint=resolved_preferred_extruder_id,
                        z_contact_mode=z_contact_mode,
                    )
                    _trace("retry-success", {"strategy": "auto-process-direct"})
                    return
                except Exception as retry_process_auto_exc:
                    retry_process_auto_text = str(retry_process_auto_exc)
                    retry_process_auto_text_lower = retry_process_auto_text.lower()
                    retry_auto_has_nozzle_setup_error = (
                        ("nozzle_volume_type not found" in retry_process_auto_text_lower)
                        or ("setup params error" in retry_process_auto_text_lower)
                    )
                    retry_auto_has_filament_mapping_error = (
                        ("some filaments can not be mapped under auto mode for multi extruder printer" in retry_process_auto_text_lower)
                        or ("some filaments can not be mapped under manual mode for multi extruder printer" in retry_process_auto_text_lower)
                        or ("cannot be mapped to correct extruders for multi-extruder printer" in retry_process_auto_text_lower)
                        or (
                            ("can not be printed on extruder" in retry_process_auto_text_lower)
                            and ("multi extruder printer" in retry_process_auto_text_lower)
                        )
                    )
                    retry_auto_has_process_compat_error = ("process not compatible with printer" in retry_process_auto_text_lower)
                    _trace(
                        "retry-failed",
                        {
                            "strategy": "auto-process-direct",
                            "error": retry_process_auto_text,
                        },
                    )
                    errors.append(f"process-auto-direct-fallback: {retry_process_auto_text[:350]}")

                    # Final rescue for persistent multi-extruder mapping/compat issues:
                    # force single-extruder operation by overriding extruder_count=1 and
                    # sending only a single filament. We also keep print_extruder_id when provided.
                    if filament_profile_value and (
                        has_filament_mapping_error
                        or has_process_compat_error
                        or retry_auto_has_filament_mapping_error
                        or retry_auto_has_process_compat_error
                    ) and is_multi_extruder_profile and not fixed_dual:
                        forced_overrides = dict(normalized_process_overrides)
                        try:
                            # Preserve preferred print nozzle if present
                            if "print_extruder_id" not in forced_overrides and "printer_extruder_id" in forced_overrides:
                                forced_overrides["print_extruder_id"] = forced_overrides.get("printer_extruder_id")
                        except Exception:
                            pass
                        forced_overrides["extruder_count"] = 1
                        forced_overrides["print_extruder_id"] = 1
                        forced_overrides["printer_extruder_id"] = 1
                        _trace(
                            "retry-start",
                            {
                                "strategy": "single-extruder-compat",
                                "reason": "force extruder_count=1 to bypass auto-mapping",
                            },
                        )
                        try:
                            _slice_stl_to_gcode(
                                input_stl,
                                output_gcode,
                                printer_profile=printer_profile_value,
                                print_profile=print_profile_value,
                                filament_profile=filament_profile_value,
                                rotation_x_degrees=rotation_x_degrees,
                                rotation_y_degrees=rotation_y_degrees,
                                rotation_z_degrees=rotation_z_degrees,
                                lift_z_mm=normalized_lift_z,
                                support_mode=normalized_support_mode,
                                support_type=normalized_support_type,
                                support_style=normalized_support_style,
                                nozzle_left_diameter=normalized_nozzle_left_diameter,
                                nozzle_right_diameter="",
                                nozzle_left_flow=normalized_nozzle_left_flow,
                                nozzle_right_flow="",
                                bed_width_mm=normalized_bed_width,
                                bed_depth_mm=normalized_bed_depth,
                                process_overrides=forced_overrides,
                                allow_support_override_fallback=False,
                                force_profile_runtime_compat=True,
                                auto_pick_blank_profiles=auto_pick_blank_profiles,
                                debug_trace=debug_trace,
                                preferred_extruder_id_hint=resolved_preferred_extruder_id,
                                z_contact_mode=z_contact_mode,
                            )
                            _trace("retry-success", {"strategy": "single-extruder-compat"})
                            return
                        except Exception as single_exc:
                            _trace(
                                "retry-failed",
                                {
                                    "strategy": "single-extruder-compat",
                                    "error": str(single_exc),
                                },
                            )
                            errors.append(f"single-extruder-compat-fallback: {str(single_exc)[:350]}")
                    if filament_profile_value and (
                        has_nozzle_setup_error
                        or has_filament_mapping_error
                        or has_process_compat_error
                        or retry_auto_has_nozzle_setup_error
                        or retry_auto_has_filament_mapping_error
                        or retry_auto_has_process_compat_error
                    ):
                        _trace(
                            "retry-start",
                            {
                                "strategy": "auto-process-and-filament-direct",
                                "reason": "auto-process retry failed while filament was explicit",
                            },
                        )
                        try:
                            _slice_stl_to_gcode(
                                input_stl,
                                output_gcode,
                                printer_profile=printer_profile_value,
                                print_profile="",
                                filament_profile="",
                                rotation_x_degrees=rotation_x_degrees,
                                rotation_y_degrees=rotation_y_degrees,
                                rotation_z_degrees=rotation_z_degrees,
                                lift_z_mm=normalized_lift_z,
                                support_mode=normalized_support_mode,
                                support_type=normalized_support_type,
                                support_style=normalized_support_style,
                                nozzle_left_diameter="",
                                nozzle_right_diameter="",
                                nozzle_left_flow="",
                                nozzle_right_flow="",
                                bed_width_mm=normalized_bed_width,
                                bed_depth_mm=normalized_bed_depth,
                                process_overrides={},
                                allow_support_override_fallback=False,
                                auto_pick_blank_profiles=False,
                                debug_trace=debug_trace,
                                preferred_extruder_id_hint=resolved_preferred_extruder_id,
                                z_contact_mode=z_contact_mode,
                            )
                            _trace("retry-success", {"strategy": "auto-process-and-filament-direct"})
                            return
                        except Exception as retry_process_filament_auto_exc:
                            _trace(
                                "retry-failed",
                                {
                                    "strategy": "auto-process-and-filament-direct",
                                    "error": str(retry_process_filament_auto_exc),
                                },
                            )
                            errors.append(
                                f"process+filament-auto-fallback: {str(retry_process_filament_auto_exc)[:350]}"
                            )

            # Final compatibility attempt for models reported as "Nothing to be sliced"
            # or similar empty-plate messages. Some Bambu CLI builds succeed only via
            # legacy export-gcode path without modern 3MF `--load-settings` chaining.
            has_nothing_to_be_sliced_error = any(
                ("nothing to be sliced" in err)
                or ("print is empty" in err)
                or ("plate is empty" in err)
                for err in errors_lower
            )
            profile_text = f"{printer_profile_value} {print_profile_value}".lower()
            is_multi_extruder_profile = any(token in profile_text for token in ("h2d", "h2c", "x2d", "dual", "idex"))
            override_extruder_count = 0
            raw_override_extruder_count = normalized_process_overrides.get("extruder_count")
            if raw_override_extruder_count is not None:
                try:
                    numbers = _extract_float_numbers(raw_override_extruder_count, max_items=1)
                    if numbers:
                        parsed_count = int(round(float(numbers[0])))
                        if parsed_count > 0:
                            override_extruder_count = parsed_count
                except Exception:
                    override_extruder_count = 0

            preferred_extruder_id = 0
            for override_key in ("print_extruder_id", "printer_extruder_id"):
                if override_key not in normalized_process_overrides:
                    continue
                try:
                    numbers = _extract_float_numbers(normalized_process_overrides.get(override_key), max_items=1)
                    if numbers:
                        parsed_extruder = int(round(float(numbers[0])))
                        if parsed_extruder > 0:
                            preferred_extruder_id = parsed_extruder
                            break
                except Exception:
                    continue

            should_retry_single_extruder_empty_plate = (
                has_nothing_to_be_sliced_error
                and allow_support_override_fallback
                and bool(filament_profile_value)
                and (is_multi_extruder_profile or override_extruder_count > 1)
            )
            if should_retry_single_extruder_empty_plate:
                forced_single_overrides = dict(normalized_process_overrides)
                forced_single_overrides["extruder_count"] = 1
                # Keep a valid preferred nozzle id for single-extruder fallback.
                # Single-extruder fallback uses the primary extruder id.
                forced_single_overrides["print_extruder_id"] = 1
                _trace(
                    "retry-start",
                    {
                        "strategy": "single-extruder-empty-plate",
                        "reason": "multi-extruder profile reports empty plate",
                        "preferred_extruder_id": preferred_extruder_id,
                    },
                )
                try:
                    _slice_stl_to_gcode(
                        input_stl,
                        output_gcode,
                        printer_profile=printer_profile_value,
                        print_profile=print_profile_value,
                        filament_profile=filament_profile_value,
                        rotation_x_degrees=rotation_x_degrees,
                        rotation_y_degrees=rotation_y_degrees,
                        rotation_z_degrees=rotation_z_degrees,
                        lift_z_mm=normalized_lift_z,
                        support_mode=normalized_support_mode,
                        support_type=normalized_support_type,
                        support_style=normalized_support_style,
                        nozzle_left_diameter=normalized_nozzle_left_diameter,
                        nozzle_right_diameter="",
                        nozzle_left_flow=normalized_nozzle_left_flow,
                        nozzle_right_flow="",
                        bed_width_mm=normalized_bed_width,
                        bed_depth_mm=normalized_bed_depth,
                        process_overrides=forced_single_overrides,
                        allow_support_override_fallback=False,
                        force_profile_runtime_compat=True,
                        auto_pick_blank_profiles=auto_pick_blank_profiles,
                        debug_trace=debug_trace,
                        preferred_extruder_id_hint=resolved_preferred_extruder_id,
                        z_contact_mode=z_contact_mode,
                        disable_legacy_retry=True,
                    )
                    _trace("retry-success", {"strategy": "single-extruder-empty-plate"})
                    return
                except Exception as single_empty_exc:
                    _trace(
                        "retry-failed",
                        {
                            "strategy": "single-extruder-empty-plate",
                            "error": str(single_empty_exc),
                        },
                    )
                    errors.append(f"single-extruder-empty-plate-fallback: {str(single_empty_exc)[:350]}")

            if has_nothing_to_be_sliced_error and str(z_contact_mode or "min").strip().lower() != "robust":
                _trace(
                    "retry-start",
                    {
                        "strategy": "z-contact-mode-robust",
                        "reason": "strict Z snap reported empty plate",
                    },
                )
                try:
                    _slice_stl_to_gcode(
                        input_stl,
                        output_gcode,
                        printer_profile=printer_profile_value,
                        print_profile=print_profile_value,
                        filament_profile=filament_profile_value,
                        rotation_x_degrees=rotation_x_degrees,
                        rotation_y_degrees=rotation_y_degrees,
                        rotation_z_degrees=rotation_z_degrees,
                        lift_z_mm=normalized_lift_z,
                        support_mode=normalized_support_mode,
                        support_type=normalized_support_type,
                        support_style=normalized_support_style,
                        nozzle_left_diameter=normalized_nozzle_left_diameter,
                        nozzle_right_diameter=normalized_nozzle_right_diameter,
                        nozzle_left_flow=normalized_nozzle_left_flow,
                        nozzle_right_flow=normalized_nozzle_right_flow,
                        bed_width_mm=normalized_bed_width,
                        bed_depth_mm=normalized_bed_depth,
                        process_overrides=normalized_process_overrides,
                        allow_support_override_fallback=False,
                        force_profile_runtime_compat=force_profile_runtime_compat,
                        auto_pick_blank_profiles=auto_pick_blank_profiles,
                        debug_trace=debug_trace,
                        preferred_extruder_id_hint=resolved_preferred_extruder_id,
                        z_contact_mode="robust",
                        disable_legacy_retry=True,
                    )
                    _trace("retry-success", {"strategy": "z-contact-mode-robust"})
                    return
                except Exception as robust_contact_exc:
                    _trace(
                        "retry-failed",
                        {
                            "strategy": "z-contact-mode-robust",
                            "error": str(robust_contact_exc),
                        },
                    )
                    errors.append(f"z-contact-robust-fallback: {str(robust_contact_exc)[:350]}")
            if has_nothing_to_be_sliced_error and not disable_legacy_retry and not preserve_settings:
                _trace(
                    "retry-start",
                    {
                        "strategy": "legacy-export-gcode",
                        "reason": "modern 3MF path reports 'Nothing to be sliced'",
                    },
                )
                try:
                    _slice_stl_to_gcode(
                        input_stl,
                        output_gcode,
                        printer_profile=printer_profile_value,
                        print_profile=print_profile_value,
                        filament_profile=filament_profile_value,
                        rotation_x_degrees=rotation_x_degrees,
                        rotation_y_degrees=rotation_y_degrees,
                        rotation_z_degrees=rotation_z_degrees,
                        lift_z_mm=normalized_lift_z,
                        support_mode=normalized_support_mode,
                        support_type="",
                        support_style="",
                        nozzle_left_diameter="",
                        nozzle_right_diameter="",
                        nozzle_left_flow="",
                        nozzle_right_flow="",
                        bed_width_mm=normalized_bed_width,
                        bed_depth_mm=normalized_bed_depth,
                        process_overrides={},
                        allow_support_override_fallback=False,
                        force_profile_runtime_compat=False,
                        auto_pick_blank_profiles=auto_pick_blank_profiles,
                        debug_trace=debug_trace,
                        preferred_extruder_id_hint=resolved_preferred_extruder_id,
                        z_contact_mode=z_contact_mode,
                        disable_legacy_retry=True,
                    )
                    _trace("retry-success", {"strategy": "legacy-export-gcode"})
                    return
                except Exception as legacy_exc:
                    _trace(
                        "retry-failed",
                        {
                            "strategy": "legacy-export-gcode",
                            "error": str(legacy_exc),
                        },
                    )
                    errors.append(f"legacy-export-gcode-fallback: {str(legacy_exc)[:350]}")

            if any("unable to create plate triangles" in err for err in errors_lower):
                guidance = (
                    " | Mangler muligvis machine/process/filament settings til modern CLI. "
                    "Sæt BAMBUSTUDIO_LOAD_SETTINGS og BAMBUSTUDIO_LOAD_FILAMENTS i .env."
                )
            if any(("nothing to be sliced" in err) or ("no object is fully in" in err) for err in errors_lower):
                guidance += " | STL blev auto-centreret, men objektet er stadig udenfor pladen eller inkompatibelt med valgt profil."
                if attempted_corner_origin:
                    guidance += " Forsøgte både center-origin og corner-origin placering."
            _trace(
                "slice-failed",
                {
                    "errors": errors,
                    "guidance": guidance,
                },
            )
            raise RuntimeError(f"BambuStudio fejl: {(' | '.join(errors) + guidance)[:1000]}")

        if not output_gcode.exists() or not output_gcode.is_file() or output_gcode.stat().st_size <= 0:
            raise RuntimeError("BambuStudio lavede ingen output-fil")
    finally:
        for temp_input in temp_slice_inputs:
            try:
                if temp_input != input_stl:
                    temp_input.unlink(missing_ok=True)
            except Exception:
                pass
        for override_file in temp_profile_overrides:
            try:
                override_file.unlink(missing_ok=True)
            except Exception:
                pass


def _unique_sliced_target(folder: Path, filename: str) -> Path:
    suffix = ".gcode.3mf"
    if not filename.lower().endswith(suffix):
        return allocate_unique_target(folder, filename)
    target = folder / filename
    number = 1
    while target.exists():
        target = folder / f"{filename[:-len(suffix)]} (slice {number}){suffix}"
        number += 1
    return target


def _archive_completed_slice_output(output_gcode: Path) -> Optional[Path]:
    try:
        if not output_gcode.exists() or not output_gcode.is_file():
            return None
    except Exception:
        return None

    try:
        BAMBU_SLICED_DIR.mkdir(parents=True, exist_ok=True)
        archive_target = _unique_sliced_target(BAMBU_SLICED_DIR, output_gcode.name)
        shutil.copy2(str(output_gcode), str(archive_target))
        return archive_target
    except Exception:
        return None


def _slice_debug_json_safe(value: Any, depth: int = 0) -> Any:
    if depth > 8:
        return "<max-depth>"

    if value is None or isinstance(value, (bool, int, float)):
        return value

    if isinstance(value, Path):
        return str(value)

    if isinstance(value, str):
        if len(value) <= 4000:
            return value
        return f"{value[:4000]}...<truncated {len(value) - 4000} chars>"

    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for idx, (key, item) in enumerate(value.items()):
            if idx >= 200:
                out["__truncated_items__"] = max(0, len(value) - idx)
                break
            out[str(key)[:200]] = _slice_debug_json_safe(item, depth + 1)
        return out

    if isinstance(value, (list, tuple, set)):
        seq = list(value)
        out_list: list[Any] = []
        for idx, item in enumerate(seq):
            if idx >= 250:
                out_list.append(f"... <truncated {len(seq) - idx} items>")
                break
            out_list.append(_slice_debug_json_safe(item, depth + 1))
        return out_list

    return str(value)[:2000]


def _slice_debug_collect_values_for_key(
    node: Any,
    key: str,
    out: list[Any],
    depth: int = 0,
    max_items: int = 10,
) -> None:
    if len(out) >= max_items or depth > 10:
        return
    if isinstance(node, dict):
        for current_key, current_value in node.items():
            if str(current_key or "").strip() == key and len(out) < max_items:
                out.append(_slice_debug_json_safe(current_value, depth=0))
            if len(out) >= max_items:
                return
            if isinstance(current_value, (dict, list, tuple)):
                _slice_debug_collect_values_for_key(current_value, key, out, depth + 1, max_items)
                if len(out) >= max_items:
                    return
        return
    if isinstance(node, (list, tuple)):
        for item in node:
            if len(out) >= max_items:
                return
            if isinstance(item, (dict, list, tuple)):
                _slice_debug_collect_values_for_key(item, key, out, depth + 1, max_items)


def _slice_debug_profile_snapshot(profile_path: Path) -> dict[str, Any]:
    snapshot: dict[str, Any] = {
        "path": str(profile_path),
        "exists": bool(profile_path.exists() and profile_path.is_file()),
    }
    if not snapshot["exists"]:
        return snapshot

    payload = _read_profile_json_payload(profile_path)
    if not isinstance(payload, dict):
        snapshot["parse_error"] = "invalid-json-object"
        return snapshot

    snapshot["top_level_key_count"] = len(payload)
    snapshot["top_level_keys"] = sorted([str(key) for key in payload.keys()])[:120]

    meta_keys = (
        "type",
        "name",
        "from",
        "setting_id",
        "printer_settings_id",
        "print_settings_id",
        "process_settings_id",
        "filament_settings_id",
        "inherits",
        "compatible_printers",
        "compatible_processes",
        "compatible_filaments",
    )
    meta: dict[str, Any] = {}
    for key in meta_keys:
        if key in payload:
            meta[key] = _slice_debug_json_safe(payload.get(key), depth=0)
    if meta:
        snapshot["meta"] = meta

    interesting_keys = (
        "extruder_count",
        "print_extruder_id",
        "printer_extruder_id",
        "filament_map_mode",
        "filament_map",
        "filament_nozzle_map",
        "filament_map_2",
        "filament_volume_map",
        "curr_bed_type",
        "extruder_ams_count",
        "different_extruder",
        "new_printer_name",
        "nozzle_volume_type",
        "nozzle_diameter",
        "nozzle_diameters",
        "nozzle_size",
        "nozzle_sizes",
        "nozzle_flow_type",
        "nozzle_flow_types",
        "filament_type",
        "filament_types",
    )
    interesting: dict[str, Any] = {}
    for key in interesting_keys:
        values: list[Any] = []
        _slice_debug_collect_values_for_key(payload, key, values, depth=0, max_items=8)
        if values:
            interesting[key] = values

    effective_settings, _effective_options = _extract_effective_process_settings_from_payload(payload)
    interesting_effective: dict[str, Any] = {}
    if effective_settings:
        for key in interesting_keys:
            if key in effective_settings:
                interesting_effective[key] = _slice_debug_json_safe(effective_settings.get(key), depth=0)
        if "default_nozzle_volume_type" in effective_settings:
            interesting_effective["default_nozzle_volume_type"] = _slice_debug_json_safe(
                effective_settings.get("default_nozzle_volume_type"),
                depth=0,
            )

    if interesting:
        snapshot["interesting"] = interesting
    if interesting_effective:
        snapshot["interesting_effective"] = interesting_effective

    return snapshot


def _record_slice_debug_event(
    trace: Optional[list[dict[str, Any]]],
    event: str,
    data: Optional[dict[str, Any]] = None,
) -> None:
    if trace is None:
        return
    try:
        safe_event = str(event or "").strip()[:120] or "event"
        entry: dict[str, Any] = {"ts": now_iso(), "event": safe_event}
        if data:
            entry["data"] = _slice_debug_json_safe(data)
        trace.append(entry)
        if len(trace) > BAMBUSTUDIO_SLICE_DEBUG_MAX_EVENTS:
            del trace[: len(trace) - BAMBUSTUDIO_SLICE_DEBUG_MAX_EVENTS]
    except Exception:
        pass


def _write_slice_debug_record(
    file_id: int,
    payload: dict[str, Any],
    preferred_dir: Optional[Path] = None,
) -> Optional[Path]:
    def _prune_debug_dir(debug_dir: Path) -> None:
        keep = int(BAMBUSTUDIO_SLICE_DEBUG_MAX_FILES)
        if keep <= 0:
            return
        try:
            candidates = [
                p for p in debug_dir.glob("slice-debug-*.json")
                if p.is_file()
            ]
            if len(candidates) <= keep:
                return
            candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            for old_path in candidates[keep:]:
                try:
                    old_path.unlink(missing_ok=True)
                except Exception:
                    continue
        except Exception:
            return

    try:
        target_dir: Optional[Path] = None
        if isinstance(preferred_dir, Path):
            try:
                preferred_dir.mkdir(parents=True, exist_ok=True)
                if preferred_dir.exists() and preferred_dir.is_dir():
                    target_dir = preferred_dir
            except Exception:
                target_dir = None
        if target_dir is None:
            BAMBU_SLICE_DEBUG_DIR.mkdir(parents=True, exist_ok=True)
            target_dir = BAMBU_SLICE_DEBUG_DIR

        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        target = target_dir / f"slice-debug-{stamp}-file-{max(0, int(file_id))}.json"
        safe_payload = _slice_debug_json_safe(payload)
        target.write_text(json.dumps(safe_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        _prune_debug_dir(target_dir)
        return target
    except Exception:
        try:
            if (
                not isinstance(preferred_dir, Path)
                or BAMBU_SLICE_DEBUG_DIR.resolve() == preferred_dir.resolve()
            ):
                return None
            BAMBU_SLICE_DEBUG_DIR.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            target = BAMBU_SLICE_DEBUG_DIR / f"slice-debug-{stamp}-file-{max(0, int(file_id))}.json"
            safe_payload = _slice_debug_json_safe(payload)
            target.write_text(json.dumps(safe_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            _prune_debug_dir(BAMBU_SLICE_DEBUG_DIR)
            return target
        except Exception:
            return None


def _latest_slice_debug_record_for_file(file_id: int, row: Any) -> Optional[dict[str, Any]]:
    safe_file_id = max(0, int(file_id or 0))
    if safe_file_id <= 0:
        return None

    candidate_dirs: list[Path] = []
    try:
        source_path = file_disk_path(row)
        if isinstance(source_path, Path):
            candidate_dirs.append(source_path.parent)
    except Exception:
        pass
    candidate_dirs.append(BAMBU_SLICE_DEBUG_DIR)

    latest_path: Optional[Path] = None
    latest_mtime = -1.0
    seen_dirs: set[str] = set()
    pattern = f"slice-debug-*-file-{safe_file_id}.json"
    for debug_dir in candidate_dirs:
        try:
            resolved_key = str(debug_dir.resolve())
        except Exception:
            resolved_key = str(debug_dir)
        if resolved_key in seen_dirs:
            continue
        seen_dirs.add(resolved_key)
        try:
            if not debug_dir.exists() or not debug_dir.is_dir():
                continue
            for debug_path in debug_dir.glob(pattern):
                if not debug_path.is_file():
                    continue
                debug_mtime = float(debug_path.stat().st_mtime)
                if debug_mtime >= latest_mtime:
                    latest_mtime = debug_mtime
                    latest_path = debug_path
        except Exception:
            continue

    if latest_path is None:
        return None

    try:
        record = json.loads(latest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        record = {"read_error": str(exc)}

    try:
        updated_at = datetime.fromtimestamp(latest_path.stat().st_mtime, tz=timezone.utc).isoformat().replace("+00:00", "Z")
    except Exception:
        updated_at = ""

    return {
        "filename": latest_path.name,
        "updated_at": updated_at,
        "record": _slice_debug_json_safe(record),
    }


# Transient progress counters for the current queue. Ownership lives in SQLite.
SLICER_STATS = dict(completed=0, errors=0, canceled=0)
SLICER_LOCK = threading.Lock()


class SliceCanceled(Exception):
    pass


def _check_slice_job() -> None:
    job = getattr(_slice_context, "job", None)
    if job is None:
        return
    with closing(get_conn()) as conn:
        if not conn.execute(
            "SELECT 1 FROM files WHERE id=? AND slice_job_id=? AND slice_status='processing'", job
        ).fetchone():
            raise SliceCanceled("Slicing annulleret")


def _process_slice_job_payload(payload: Dict[str, Any]) -> None:
    file_id = int(payload["file_id"])
    actor = payload.get("requested_by") or "system"
    job_id = payload.get("job_id")
    if not job_id:
        # Synchronous jobs (including the image smoke test) use the same transitions.
        job_id = secrets.token_hex(16)
        if not _set_file_slice_state(file_id, "queued", actor=actor, job_id=job_id):
            return
    if not _set_file_slice_state(file_id, "processing", actor=actor, job_id=job_id):
        return
    _slice_context.job = (file_id, job_id)
    try:
        with tempfile.TemporaryDirectory(prefix="fjord3d-slice-") as workdir:
            _slice_context.filaments = {}
            _slice_context.color = payload.get("filament_color", "")
            if payload.get("private_filaments"):
                root = _find_bambu_profile_root(_resolve_bambustudio_executable())
                _slice_context.filaments = filament_profiles.materialize(
                    Path(workdir), payload["private_filaments"], root)
            _run_slice_job(payload, file_id, job_id, Path(workdir))
    except Exception as exc:
        _set_file_slice_state(file_id, "error", str(exc), actor=actor, job_id=job_id)
    finally:
        del _slice_context.job
        _slice_context.__dict__.pop("filaments", None)
        _slice_context.__dict__.pop("color", None)
        with closing(get_conn()) as conn:
            row = conn.execute("SELECT slice_status FROM files WHERE id=? AND slice_job_id=?",
                               (file_id, job_id)).fetchone()
        outcome = row["slice_status"] if row else "canceled"
        counter = {"ready": "completed", "canceled": "canceled"}.get(outcome, "errors")
        with SLICER_LOCK:
            SLICER_STATS[counter] += 1


def _run_slice_job(payload: dict, file_id: int, job_id: str, workdir: Path) -> None:
    requested_by = str(payload.get("requested_by") or "").strip()
    fast_slice = bool(payload.get("fast_slice"))
    printer_profile = str(payload.get("printer_profile") or "").strip()
    print_profile = str(payload.get("print_profile") or "").strip()
    filament_profile = str(payload.get("filament_profile") or "").strip()
    support_mode = _normalize_slice_support_mode(payload.get("support_mode"))
    support_type = _normalize_slice_support_type(payload.get("support_type"))
    support_style = _normalize_slice_support_style(payload.get("support_style"))
    nozzle_left_diameter = _normalize_slice_nozzle_diameter(payload.get("nozzle_left_diameter"))
    nozzle_right_diameter = _normalize_slice_nozzle_diameter(payload.get("nozzle_right_diameter"))
    nozzle_left_flow = _normalize_slice_nozzle_flow(payload.get("nozzle_left_flow"))
    nozzle_right_flow = _normalize_slice_nozzle_flow(payload.get("nozzle_right_flow"))
    if support_mode == "off":
        support_type = ""
        support_style = ""
    rotation_x_degrees = _normalize_rotation_degrees(payload.get("rotation_x_degrees"))
    rotation_y_degrees = _normalize_rotation_degrees(payload.get("rotation_y_degrees"))
    rotation_z_degrees = _normalize_rotation_degrees(payload.get("rotation_z_degrees"))
    # Ignore queued/API lift and always snap to plate during slicing.
    lift_z_mm = 0.0
    bed_width_mm = _normalize_bed_size_mm(payload.get("bed_width_mm"))
    bed_depth_mm = _normalize_bed_size_mm(payload.get("bed_depth_mm"))
    process_overrides = _normalize_slice_process_overrides(payload.get("process_overrides"))
    slice_debug_trace: list[dict[str, Any]] = []
    slice_error_text = ""
    canceled = False
    folder_path = ""
    target_name = ""
    _record_slice_debug_event(
        slice_debug_trace,
        "worker-payload",
        {
            "file_id": file_id,
            "requested_by": requested_by,
            "fast_slice": bool(fast_slice),
            "printer_profile": printer_profile,
            "print_profile": print_profile,
            "filament_profile": filament_profile,
            "support_mode": support_mode,
            "support_type": support_type,
            "support_style": support_style,
            "nozzle_left_diameter": nozzle_left_diameter,
            "nozzle_right_diameter": nozzle_right_diameter,
            "nozzle_left_flow": nozzle_left_flow,
            "nozzle_right_flow": nozzle_right_flow,
            "rotation_x_degrees": rotation_x_degrees,
            "rotation_y_degrees": rotation_y_degrees,
            "rotation_z_degrees": rotation_z_degrees,
            "lift_z_mm": lift_z_mm,
            "bed_width_mm": bed_width_mm,
            "bed_depth_mm": bed_depth_mm,
            "process_overrides": process_overrides,
        },
    )
    if file_id <= 0:
        return

    with closing(get_conn()) as conn:
        row = conn.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()

    if row is None:
        _record_slice_debug_event(slice_debug_trace, "worker-file-missing", {"file_id": file_id})
        return

    folder_path = normalize_folder_path(str(row["folder_path"] or ""))
    target_name = str(row["filename"] or "")
    _record_slice_debug_event(
        slice_debug_trace,
        "worker-file-row",
        {
            "folder_path": folder_path,
            "filename": target_name,
            "ext": str(row["ext"] or "").lower(),
        },
    )

    ext = _effective_file_ext(row["ext"], row["filename"])
    if not _supports_slicing_for_ext(ext):
        _record_slice_debug_event(
            slice_debug_trace,
            "worker-invalid-ext",
            {
                "ext": ext,
            },
        )
        raise ValueError("Slicing understøtter STL og 3MF")

    output_path: Optional[Path] = None
    source_path_for_debug: Optional[Path] = None
    try:
        source_path = file_disk_path(row)
        source_path_for_debug = source_path
        if ext == ".3mf":
            model = slice_geometry.project_mesh(source_path, plate=payload.get("source_plate", 1),
                                                source_model=payload.get("source_model"))
            if (payload.get("geometry") or {}).get("edits"):
                payload["geometry"]["volume_counts"] = model.metadata["volume_counts"]
            source_path = workdir / "import.stl"
            model.export(source_path)
            plan = payload.get("plate")
            if plan and "extra" in plan:
                plan["extra"] = [str(source_path) if path is None else path for path in plan["extra"]]
                if plan.get("layout"):
                    for item in plan["layout"]["objects"][1:]:
                        if item["path"] is None:
                            item["path"] = str(source_path)
        _, folder_abs = folder_abs_path(folder_path)
        base_name = Path(str(row["filename"] or "model.stl")).stem
        print_file_name = sanitize_filename(f"{base_name}.gcode.3mf")
        output_path = workdir / print_file_name
        _record_slice_debug_event(
            slice_debug_trace,
            "worker-slice-start",
            {
                "source_path": str(source_path),
                "output_path": str(output_path),
            },
        )

        if fast_slice:
            _slice_stl_to_gcode_fast(
                source_path,
                output_path,
                debug_trace=slice_debug_trace,
            )
        else:
            _slice_stl_to_gcode(
                source_path,
                output_path,
                printer_profile=printer_profile,
                print_profile=print_profile,
                filament_profile=filament_profile,
                rotation_x_degrees=rotation_x_degrees,
                rotation_y_degrees=rotation_y_degrees,
                rotation_z_degrees=rotation_z_degrees,
                lift_z_mm=lift_z_mm,
                support_mode=support_mode,
                support_type=support_type,
                support_style=support_style,
                nozzle_left_diameter=nozzle_left_diameter,
                nozzle_right_diameter=nozzle_right_diameter,
                nozzle_left_flow=nozzle_left_flow,
                nozzle_right_flow=nozzle_right_flow,
                bed_width_mm=bed_width_mm,
                bed_depth_mm=bed_depth_mm,
                process_overrides=process_overrides,
                plate=payload.get("plate"),
                geometry=payload.get("geometry"),
                debug_trace=slice_debug_trace,
            )
        _record_slice_debug_event(
            slice_debug_trace,
            "worker-slice-complete",
            {
                "output_path": str(output_path),
                "output_bytes": int(output_path.stat().st_size) if output_path.exists() else 0,
            },
        )

        _check_slice_job()
        if not fast_slice and not payload.get("plate"):
            slice_materials.verify_single(output_path, printer_profile, print_profile, filament_profile,
                                          [nozzle_left_flow, nozzle_right_flow],
                                          int(process_overrides.get("print_extruder_id") or 0),
                                          payload.get("filament_color", ""))
        # No job can be canceled once it has claimed publication. Canceled
        # and superseded jobs only ever write into their private directory.
        if not _set_file_slice_state(file_id, "publishing", actor=requested_by, job_id=job_id):
            raise SliceCanceled()
        with output_path.open("rb") as generated:
            artifact_digest = printer_api.digest(generated)
        target = _unique_sliced_target(folder_abs, print_file_name)
        shutil.move(str(output_path), str(target))
        output_path = target
        creator = requested_by or str(row["uploaded_by"] or "slicer")
        result_row = upsert_file_record(
            folder_path=folder_path,
            filename=output_path.name,
            disk_path=output_path,
            uploaded_by=creator,
            upload_client_id=None,
        )

        with closing(get_conn()) as db:
            db.execute("INSERT OR REPLACE INTO slice_artifacts VALUES (?,?)", (result_row["id"], artifact_digest))
            printer_filaments.save(db, result_row["id"], payload.get("assignment"))
            db.commit()
        archived_path = _archive_completed_slice_output(output_path)
        if archived_path is not None:
            try:
                log_activity(
                    kind="slice",
                    action="archived",
                    message=f"Sliced fil kopieret til bambu/sliced ({int(archived_path.stat().st_size)} bytes)",
                    level="info",
                    folder_path="bambu/sliced",
                    target=str(archived_path.name),
                    actor=requested_by or "system",
                    file_id=file_id,
                )
            except Exception:
                pass

        if _set_file_slice_state(file_id, "ready", actor=requested_by or "system", job_id=job_id,
                                 result_id=result_row["id"]):
            # Paired print files are hidden in the list, so no UI request
            # will enqueue their embedded thumbnail.
            try:
                enqueue_thumbnail(result_row["id"])
            except Exception:
                app.logger.warning("Print thumbnail could not be queued", exc_info=True)
    except SliceCanceled:
        canceled = True
        return
    except Exception as exc:
        slice_error_text = str(exc)
        _record_slice_debug_event(
            slice_debug_trace,
            "worker-slice-error",
            {
                "error": slice_error_text,
            },
        )
        try:
            if output_path and output_path.exists() and output_path.is_file():
                output_path.unlink(missing_ok=True)
        except Exception:
            pass
        _set_file_slice_state(file_id, "error", slice_error_text, actor=requested_by or "system", job_id=job_id)
    finally:
        should_write_debug = bool(slice_error_text) or BAMBUSTUDIO_SLICE_DEBUG_ALWAYS
        if should_write_debug:
            debug_payload = {
                "file_id": file_id,
                "requested_by": requested_by,
                "status": "canceled" if canceled else "error" if slice_error_text else "ready",
                "error": slice_error_text,
                "folder_path": folder_path,
                "target": target_name,
                "trace": slice_debug_trace,
            }
            debug_target_dir = source_path_for_debug.parent if isinstance(source_path_for_debug, Path) else None
            debug_path = _write_slice_debug_record(file_id, debug_payload, preferred_dir=debug_target_dir)
            if debug_path is not None:
                rel_path = str(debug_path)
                try:
                    rel_path = str(debug_path.relative_to(DATA_DIR)).replace("\\", "/")
                except Exception:
                    pass
                log_activity(
                    kind="slice",
                    action="debug",
                    message=f"Slice debug gemt ({rel_path})",
                    level="warn" if slice_error_text else "info",
                    folder_path=folder_path,
                    target=target_name,
                    actor=requested_by or "system",
                    file_id=file_id,
                )


def _next_slice_job() -> Optional[dict]:
    # Only the dispatcher holding the interprocess lock may call this.
    # A processing row under that lock means the previous owner disappeared.
    while True:
        with closing(get_conn()) as conn:
            row = conn.execute("""
                SELECT f.id, f.slice_status, f.slice_job_id, j.payload, j.attempts
                FROM files AS f LEFT JOIN slice_jobs AS j
                    ON j.file_id=f.id AND j.job_id=f.slice_job_id
                WHERE f.slice_status IN ('queued','processing','publishing')
                ORDER BY j.rowid LIMIT 1
            """).fetchone()
        if row is None:
            return None
        file_id, status, job_id, raw, attempts = row
        try:
            payload = json.loads(raw or "null")
        except ValueError:
            payload = None
        if status == "publishing":
            reason = "Gemning afbrudt. Kontrollér printfilen i mappen før ny slicing."
        elif not isinstance(payload, dict) or payload.get("file_id") != file_id or payload.get("job_id") != job_id:
            reason = "Slicing afbrudt uden gemte indstillinger. Start slicing igen."
        elif attempts >= 2:
            reason = "Slicing blev afbrudt igen. Kontrollér modellen og start slicing igen."
        elif SLICING_DISABLED:
            reason = "Slicing er slået fra. Start jobbet igen, når slicing er aktiveret."
        else:
            if status == "processing":
                with closing(get_conn()) as conn:
                    changed = conn.execute(
                        "UPDATE files SET slice_status='queued', slice_updated_at=? "
                        "WHERE id=? AND slice_job_id=? AND slice_status='processing'",
                        (now_iso(), file_id, job_id))
                    conn.commit()
                    if not changed.rowcount:
                        continue
                app.logger.warning("Resuming interrupted slice for file %s", file_id)
            return payload
        _set_file_slice_state(file_id, "error", reason, job_id=job_id)


def _drain_slice_queue() -> None:
    # Keep one dispatcher across web workers without holding any database
    # transaction open during slicing. The OS releases the lock on exit.
    with DB_PATH.with_suffix(".slice.lock").open("a") as lock:
        if os.name == "posix":
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        while (payload := _next_slice_job()) is not None:
            _process_slice_job_payload(payload)
        with SLICER_LOCK:
            SLICER_STATS.update(completed=0, errors=0, canceled=0)


def _slice_worker_loop() -> None:
    while True:
        SLICE_WAKE.wait()
        SLICE_WAKE.clear()
        try:
            _drain_slice_queue()
        except Exception:
            app.logger.exception("Slice worker failed")
            time.sleep(3)
            SLICE_WAKE.set()


def _start_slice_worker_if_needed() -> None:
    global SLICE_WORKER_STARTED
    with SLICE_WORKER_LOCK:
        if not SLICE_WORKER_STARTED:
            threading.Thread(target=_slice_worker_loop, daemon=True, name="slice-worker").start()
            SLICE_WORKER_STARTED = True
        SLICE_WAKE.set()


def resume_slice_queue() -> None:
    with closing(get_conn()) as conn:
        if conn.execute("SELECT 1 FROM files WHERE slice_status IN ('queued','processing','publishing') LIMIT 1").fetchone():
            _start_slice_worker_if_needed()


def enqueue_slice_job(
    file_id: int,
    requested_by: str,
    printer_profile: str = "",
    print_profile: str = "",
    filament_profile: str = "",
    support_mode: str = "auto",
    support_type: str = "",
    support_style: str = "",
    nozzle_left_diameter: str = "",
    nozzle_right_diameter: str = "",
    nozzle_left_flow: str = "",
    nozzle_right_flow: str = "",
    rotation_x_degrees: float = 0.0,
    rotation_y_degrees: float = 0.0,
    rotation_z_degrees: float = 0.0,
    lift_z_mm: float = 0.0,
    bed_width_mm: float = 0.0,
    bed_depth_mm: float = 0.0,
    process_overrides: Optional[dict[str, Any]] = None,
    fast_slice: bool = False,
    plate: Optional[dict] = None,
    geometry: Optional[dict] = None,
    source_plate: int = 1,
    source_model: Optional[int] = None,
    private_filaments: Optional[dict] = None,
    filament_color: str = "",
    assignment: Optional[dict] = None,
) -> Optional[str]:
    fid = int(file_id)
    job_id = secrets.token_hex(16)
    normalized_rotation_x = _normalize_rotation_degrees(rotation_x_degrees)
    normalized_rotation_y = _normalize_rotation_degrees(rotation_y_degrees)
    normalized_rotation_z = _normalize_rotation_degrees(rotation_z_degrees)
    # Lift is intentionally disabled; slicer always snaps to plate.
    normalized_lift_z = 0.0
    normalized_support_mode = _normalize_slice_support_mode(support_mode)
    normalized_support_type = _normalize_slice_support_type(support_type)
    normalized_support_style = _normalize_slice_support_style(support_style)
    normalized_nozzle_left_diameter = _normalize_slice_nozzle_diameter(nozzle_left_diameter)
    normalized_nozzle_right_diameter = _normalize_slice_nozzle_diameter(nozzle_right_diameter)
    normalized_nozzle_left_flow = _normalize_slice_nozzle_flow(nozzle_left_flow)
    normalized_nozzle_right_flow = _normalize_slice_nozzle_flow(nozzle_right_flow)
    if normalized_support_mode == "off":
        normalized_support_type = ""
        normalized_support_style = ""
    normalized_bed_width = _normalize_bed_size_mm(bed_width_mm)
    normalized_bed_depth = _normalize_bed_size_mm(bed_depth_mm)
    normalized_process_overrides = _normalize_slice_process_overrides(process_overrides or {})
    payload = {
        "job_id": job_id,
        "plate": plate,
        "geometry": geometry,
        "source_plate": source_plate,
        "source_model": source_model,
        "private_filaments": private_filaments,
        "filament_color": filament_color,
        "assignment": assignment,
        "file_id": fid,
        "requested_by": str(requested_by or ""),
        "fast_slice": bool(fast_slice),
        "printer_profile": str(printer_profile or "").strip(),
        "print_profile": str(print_profile or "").strip(),
        "filament_profile": str(filament_profile or "").strip(),
        "support_mode": normalized_support_mode,
        "support_type": normalized_support_type,
        "support_style": normalized_support_style,
        "nozzle_left_diameter": normalized_nozzle_left_diameter,
        "nozzle_right_diameter": normalized_nozzle_right_diameter,
        "nozzle_left_flow": normalized_nozzle_left_flow,
        "nozzle_right_flow": normalized_nozzle_right_flow,
        "rotation_x_degrees": normalized_rotation_x,
        "rotation_y_degrees": normalized_rotation_y,
        "rotation_z_degrees": normalized_rotation_z,
        "lift_z_mm": normalized_lift_z,
        "bed_width_mm": normalized_bed_width,
        "bed_depth_mm": normalized_bed_depth,
        "process_overrides": normalized_process_overrides,
    }
    if not _set_file_slice_state(fid, "queued", actor=requested_by, job_id=job_id, payload=payload):
        return None
    _start_slice_worker_if_needed()
    return job_id


def _score_3mf_thumbnail_candidate(name: str) -> tuple[int, str]:
    normalized = str(name or "").replace("\\", "/").lower()
    suffix = Path(normalized).suffix
    ext_score = 0 if suffix == ".png" else 8

    plate_match = re.search(r"(?:^|/)plate_(\d+)(?:_small)?\.(?:png|jpe?g|webp)$", normalized)
    if plate_match:
        try:
            plate_num = int(plate_match.group(1))
        except Exception:
            plate_num = 999
        small_penalty = 20 if "_small." in normalized else 0
        return (100 + min(plate_num, 999) + small_penalty + ext_score, normalized)

    if re.search(r"(?:^|/)(thumbnail|preview|cover)\.(?:png|jpe?g|webp)$", normalized):
        return (200 + ext_score, normalized)

    if re.search(r"(?:^|/)(top|pick)_\d+\.(?:png|jpe?g|webp)$", normalized):
        return (300 + ext_score, normalized)

    if normalized.startswith("metadata/"):
        return (400 + ext_score, normalized)

    return (500 + ext_score, normalized)


def _score_pwscene_thumbnail_candidate(name: str) -> tuple[int, str]:
    normalized = str(name or "").replace("\\", "/").lower()
    suffix = Path(normalized).suffix
    ext_score = 0 if suffix == ".png" else 8

    preview_image_match = re.search(r"(?:^|/)preview/image_(\d+)\.(?:png|jpe?g|webp)$", normalized)
    if preview_image_match:
        try:
            image_num = int(preview_image_match.group(1))
        except Exception:
            image_num = 999
        return (10 + min(image_num, 999) + ext_score, normalized)

    if re.search(r"(?:^|/)preview/(?:thumbnail|preview|cover)\.(?:png|jpe?g|webp)$", normalized):
        return (25 + ext_score, normalized)

    if re.search(r"(?:^|/)(thumbnail|preview|cover)\.(?:png|jpe?g|webp)$", normalized):
        return (40 + ext_score, normalized)

    # Reuse 3MF-style scoring as a fallback for non-standard naming.
    fallback_score, _ = _score_3mf_thumbnail_candidate(normalized)
    return (200 + fallback_score + ext_score, normalized)


def _write_embedded_image_thumbnail(image_data: bytes, output_png: Path, *, size_px: int, transparent: bool = False) -> bool:
    if Image is None or ImageOps is None:
        return False
    if not image_data:
        return False

    try:
        safe_size_px = max(96, int(size_px or THUMB_SIZE_PX))
        resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS", getattr(Image, "LANCZOS", 1))
        with Image.open(io.BytesIO(image_data)) as src_img:
            img = ImageOps.exif_transpose(src_img)
            img = img.convert("RGBA")
            side = safe_size_px
            if transparent:
                # A 3MF can have a valid but fully transparent PNG for an empty plate.
                # Let the caller try the next plate before accepting the preview.
                bounds = img.getbbox()
                if not bounds:
                    return False
                img = img.crop(bounds)
                side = round(safe_size_px * .78)
            img = ImageOps.contain(img, (side, side), method=resampling)
            background = (0, 0, 0, 0) if transparent else (15, 23, 33, 255)
            canvas = Image.new("RGBA", (safe_size_px, safe_size_px), background)
            offset = ((safe_size_px - img.width) // 2, (safe_size_px - img.height) // 2)
            canvas.alpha_composite(img, offset)
            output_png.parent.mkdir(parents=True, exist_ok=True)
            canvas.save(str(output_png), format="PNG")
        return output_png.exists() and output_png.stat().st_size > 0
    except Exception:
        try:
            output_png.unlink(missing_ok=True)
        except Exception:
            pass
        return False


def _write_3mf_embedded_thumbnail(archive_path: Path, output_png: Path, *, size_px: int) -> bool:
    if Image is None or ImageOps is None:
        return False

    allowed_suffixes = {".png", ".jpg", ".jpeg", ".webp"}
    try:
        with zipfile.ZipFile(archive_path, "r") as zf:
            candidates = []
            for info in zf.infolist():
                name = str(info.filename or "").replace("\\", "/")
                suffix = Path(name.lower()).suffix
                if suffix not in allowed_suffixes:
                    continue
                if info.file_size <= 0 or info.file_size > THREEMF_THUMBNAIL_MAX_IMAGE_BYTES:
                    continue
                if info.compress_type not in ZIP_UPLOAD_ALLOWED_COMPRESSION_METHODS:
                    continue
                candidates.append((_score_3mf_thumbnail_candidate(name), info))

            if not candidates:
                return False

            safe_size_px = max(96, int(size_px or THUMB_SIZE_PX))
            for _, info in sorted(candidates, key=lambda item: item[0]):
                try:
                    with zf.open(info, "r") as fp:
                        data = fp.read(THREEMF_THUMBNAIL_MAX_IMAGE_BYTES + 1)
                    if not data or len(data) > THREEMF_THUMBNAIL_MAX_IMAGE_BYTES:
                        continue
                    if _write_embedded_image_thumbnail(data, output_png, size_px=safe_size_px, transparent=True):
                        return True
                except Exception:
                    try:
                        output_png.unlink(missing_ok=True)
                    except Exception:
                        pass
                    continue
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError):
        return False
    except Exception:
        return False

    return False


def _write_pwscene_embedded_thumbnail(scene_path: Path, output_png: Path, *, size_px: int) -> bool:
    if Image is None or ImageOps is None:
        return False

    allowed_suffixes = {".png", ".jpg", ".jpeg", ".webp"}
    try:
        with zipfile.ZipFile(scene_path, "r") as zf:
            candidates = []
            for info in zf.infolist():
                if info.is_dir():
                    continue
                name = str(info.filename or "").replace("\\", "/")
                suffix = Path(name.lower()).suffix
                if suffix not in allowed_suffixes:
                    continue
                if info.file_size <= 0 or info.file_size > THREEMF_THUMBNAIL_MAX_IMAGE_BYTES:
                    continue
                if info.compress_type not in ZIP_UPLOAD_ALLOWED_COMPRESSION_METHODS:
                    continue
                candidates.append((_score_pwscene_thumbnail_candidate(name), info))

            if not candidates:
                return False

            safe_size_px = max(96, int(size_px or THUMB_SIZE_PX))
            for _, info in sorted(candidates, key=lambda item: item[0]):
                try:
                    with zf.open(info, "r") as fp:
                        data = fp.read(THREEMF_THUMBNAIL_MAX_IMAGE_BYTES + 1)
                    if not data or len(data) > THREEMF_THUMBNAIL_MAX_IMAGE_BYTES:
                        continue
                    if _write_embedded_image_thumbnail(data, output_png, size_px=safe_size_px):
                        return True
                except Exception:
                    try:
                        output_png.unlink(missing_ok=True)
                    except Exception:
                        pass
                    continue
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError):
        return False
    except Exception:
        return False

    return False


def _read_lys_manifest(scene_path: Path) -> tuple[dict[str, Any], int]:
    try:
        with scene_path.open("rb") as fh:
            prefix = fh.read(max(4096, int(LYS_MANIFEST_READ_BYTES)))
    except OSError:
        return {}, 0

    json_start = prefix.find(b"{")
    if json_start < 0:
        return {}, 0

    json_end = 0
    manifest: dict[str, Any] = {}
    try:
        hinted_len = int.from_bytes(prefix[12:16], "little", signed=False) if len(prefix) >= 16 else 0
        if 2 <= hinted_len <= len(prefix) - json_start:
            manifest = json.loads(prefix[json_start : json_start + hinted_len].decode("utf-8"))
            json_end = json_start + hinted_len
    except Exception:
        manifest = {}
        json_end = 0

    if not manifest:
        try:
            text = prefix[json_start:].decode("utf-8", "replace")
            parsed, end = json.JSONDecoder().raw_decode(text)
            if isinstance(parsed, dict):
                manifest = parsed
                json_end = json_start + len(text[:end].encode("utf-8"))
        except Exception:
            return {}, 0

    payload_start = json_end
    while payload_start < len(prefix) and prefix[payload_start] == 0:
        payload_start += 1
    return manifest, payload_start


def _write_lys_embedded_thumbnail(scene_path: Path, output_png: Path, *, size_px: int) -> bool:
    if Image is None or ImageOps is None:
        return False

    manifest, payload_start = _read_lys_manifest(scene_path)
    files = manifest.get("mangoFiles") if isinstance(manifest, dict) else None
    if not isinstance(files, dict) or payload_start <= 0:
        return False

    allowed_suffixes = {".png", ".jpg", ".jpeg", ".webp"}
    try:
        total_size = scene_path.stat().st_size
    except OSError:
        return False

    candidates: list[tuple[tuple[int, str], str, int, int]] = []
    for raw_name, raw_meta in files.items():
        name = str(raw_name or "").replace("\\", "/")
        suffix = Path(name.lower()).suffix
        if suffix not in allowed_suffixes or not isinstance(raw_meta, dict):
            continue
        try:
            offset = int(str(raw_meta.get("offset") or "0").strip())
            image_size = int(raw_meta.get("size") or 0)
        except Exception:
            continue
        if offset < 0 or image_size <= 0 or image_size > THREEMF_THUMBNAIL_MAX_IMAGE_BYTES:
            continue
        absolute_offset = payload_start + offset
        if absolute_offset < payload_start or absolute_offset + image_size > total_size:
            continue
        candidates.append((_score_3mf_thumbnail_candidate(name), name, absolute_offset, image_size))

    if not candidates:
        return False

    try:
        with scene_path.open("rb") as fh:
            for _, _name, absolute_offset, image_size in sorted(candidates, key=lambda item: item[0]):
                try:
                    fh.seek(absolute_offset)
                    data = fh.read(image_size)
                    if not data or len(data) != image_size:
                        continue
                    if _write_embedded_image_thumbnail(data, output_png, size_px=size_px):
                        return True
                except Exception:
                    try:
                        output_png.unlink(missing_ok=True)
                    except Exception:
                        pass
                    continue
    except OSError:
        return False

    return False


def _format_bytes_compact(num_bytes: int) -> str:
    value = float(max(0, int(num_bytes or 0)))
    units = ("bytes", "KB", "MB", "GB", "TB")
    idx = 0
    while value >= 1024.0 and idx < len(units) - 1:
        value /= 1024.0
        idx += 1
    if idx == 0:
        return f"{int(value)} {units[idx]}"
    return f"{value:.1f} {units[idx]}"


class ThumbnailSkipped(RuntimeError):
    """Raised when a thumbnail is intentionally skipped for safety."""


def _mesh_render_source_exceeds_limit(mesh_path: Path) -> bool:
    if THUMB_MESH_RENDER_MAX_BYTES <= 0:
        return False
    try:
        return int(mesh_path.stat().st_size) > int(THUMB_MESH_RENDER_MAX_BYTES)
    except Exception:
        return False


def _ensure_mesh_render_source_within_limit(mesh_path: Path, *, context: str = "Thumbnail") -> None:
    if THUMB_MESH_RENDER_MAX_BYTES <= 0:
        return
    try:
        size = int(mesh_path.stat().st_size)
    except Exception:
        return
    if size <= THUMB_MESH_RENDER_MAX_BYTES:
        return
    raise ThumbnailSkipped(
        f"{context} sprunget over: filen er {_format_bytes_compact(size)}, "
        f"over graensen paa {_format_bytes_compact(THUMB_MESH_RENDER_MAX_BYTES)}."
    )


def _load_mesh_for_thumbnail(mesh_path: Path):
    import trimesh

    if mesh_path.suffix.lower() == ".3mf":
        # Use the same bounded, plate-aware geometry importer as the slicer.
        # The generic trimesh 3MF loader requires optional dependencies and
        # can merge multiple build plates into one oversized scene.
        loaded = slice_geometry.project_mesh(mesh_path, first_nonempty=True)
    else:
        loaded = trimesh.load(str(mesh_path), force="mesh", process=False)
    if isinstance(loaded, trimesh.Trimesh):
        mesh = loaded
    else:
        loaded = trimesh.load(str(mesh_path), force="scene", process=False)
    if isinstance(loaded, trimesh.Scene):
        meshes = []
        for geom in loaded.geometry.values():
            if isinstance(geom, trimesh.Trimesh):
                meshes.append(geom.copy())
        if not meshes:
            raise RuntimeError("No mesh geometry in scene")
        mesh = trimesh.util.concatenate(meshes)
    elif isinstance(loaded, trimesh.Trimesh):
        mesh = loaded
    else:
        raise RuntimeError("Unsupported mesh payload")

    if mesh.is_empty:
        raise RuntimeError("Mesh is empty")
    mesh.remove_unreferenced_vertices()
    if mesh.faces is None or len(mesh.faces) == 0:
        raise RuntimeError("Mesh has no faces")
    return mesh


def _convert_step_to_obj(input_path: Path, temp_dir: Path) -> Tuple[Optional[Path], str]:
    assimp_bin = shutil.which("assimp")
    if not assimp_bin:
        return None, "assimp command not found in container"

    output_path = temp_dir / f"{input_path.stem}.obj"
    commands = [
        [assimp_bin, "export", str(input_path), str(output_path)],
        [assimp_bin, "export", str(input_path), str(output_path), "-fobj"],
    ]

    last_error = ""
    for cmd in commands:
        try:
            proc = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=360,
            )
        except Exception as exc:
            last_error = str(exc)
            continue

        if proc.returncode == 0 and output_path.exists() and output_path.stat().st_size > 0:
            return output_path, ""

        err = (proc.stderr or proc.stdout or "").strip()
        if err:
            last_error = err

    return None, last_error or "assimp could not convert STEP file"


def _remove_model_preview(file_id: int) -> None:
    try:
        (PREVIEW_MODELS_DIR / f"preview-{int(file_id)}.glb").unlink(missing_ok=True)
    except OSError:
        pass


def _ensure_preview_glb_for_row(file_row: sqlite3.Row) -> Optional[Path]:
    ext = str(file_row["ext"] or "").lower()
    file_id = int(file_row["id"])
    source_path = file_disk_path(file_row)
    if not source_path.exists() or not source_path.is_file():
        return None

    # For native GLB/GLTF, just return the original path
    if ext in {".glb", ".gltf"}:
        return source_path

    PREVIEW_MODELS_DIR.mkdir(parents=True, exist_ok=True)
    preview_path = PREVIEW_MODELS_DIR / f"preview-{file_id}.glb"

    try:
        src_mtime = source_path.stat().st_mtime_ns
    except Exception:
        src_mtime = 0
    # Regenerate if preview missing or older than source
    if not preview_path.exists() or preview_path.stat().st_mtime_ns < src_mtime:
        # Prepare a loadable mesh path
        render_source = source_path
        with tempfile.TemporaryDirectory(prefix="preview-", dir=PREVIEW_MODELS_DIR) as tmp:
            tmp_dir = Path(tmp)
            _ensure_mesh_render_source_within_limit(source_path, context="3D preview")
            if ext in {".step", ".stp"}:
                converted_obj, convert_error = _convert_step_to_obj(source_path, tmp_dir)
                if not converted_obj:
                    raise RuntimeError(f"STEP conversion failed: {convert_error}")
                render_source = converted_obj

            _ensure_mesh_render_source_within_limit(render_source, context="3D preview")
            loaded = _load_mesh_for_thumbnail(render_source)
            if loaded is None:
                raise RuntimeError("Preview: unable to load mesh")
            # Center model around origin for nicer framing in viewer
            try:
                bounds = loaded.bounds
                center = (bounds[0] + bounds[1]) / 2.0
                loaded.apply_translation(-center)
            except Exception:
                pass
            # Export to GLB using trimesh (requires pygltflib)
            glb_bytes = loaded.export(file_type="glb")
            if isinstance(glb_bytes, (bytes, bytearray)):
                # A hover and a full preview can race. Only publish complete GLBs.
                pending = tmp_dir / "model.glb"
                pending.write_bytes(glb_bytes)
                pending.replace(preview_path)
            else:
                # Some versions may return a file path
                temp_glb = Path(str(glb_bytes))
                if temp_glb.exists():
                    temp_glb.replace(preview_path)
                else:
                    raise RuntimeError("Preview: glb export failed")

    return preview_path if preview_path.exists() else None


def _turntable_available() -> bool:
    return (Image is not None and Path("/usr/bin/xvfb-run").is_file()
            and (ROOT_DIR / "static/vendor/three/build/three.module.min.js").is_file()
            and Path("/usr/lib/python3/dist-packages/gi").is_dir())


# Multiple process presets can use identical geometry. Retain only the encoded
# images and digests, never the original files, identities or triangle buffers.
_TURNTABLE_FRAMES: dict[tuple[int, bytes], bytes] = {}
_TURNTABLE_LOCK = threading.Lock()


def _render_turntable_frame(triangles: Any, output_png: Path, size: int) -> None:
    import numpy as np

    # Only send numeric vertex data to the offline browser, never the upload or app secrets.
    # Supersample before downscaling, including the alpha channel along thin edges.
    pixels = min(2048, size * 2)
    vertices = np.asarray(triangles, dtype="<f4").tobytes()
    key = (size, hashlib.sha256(vertices).digest())
    with _TURNTABLE_LOCK:
        cached = _TURNTABLE_FRAMES.get(key)
    if cached is not None:
        output_png.write_bytes(cached)
        return
    with tempfile.TemporaryDirectory(prefix="fjord-frame-") as work:
        result = subprocess.run(
            ["/usr/bin/xvfb-run", "-a", "timeout", "-k", "2s", "25s", "/usr/bin/python3",
             "-I", str(ROOT_DIR / "thumbnail_frame.py"), str(pixels)],
            input=vertices, capture_output=True,
            env={"PATH": os.defpath, "HOME": work, "XDG_CACHE_HOME": work, "LANG": "C.UTF-8",
                 "LIBGL_ALWAYS_SOFTWARE": "1", "LP_NUM_THREADS": "2"},
            timeout=32, check=True,
        )
    with Image.open(io.BytesIO(result.stdout)) as frame:
        if frame.size != (pixels, pixels) or not frame.getbbox():
            raise ValueError("Empty turntable frame")
        encoded = io.BytesIO()
        frame.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS).save(encoded, "PNG")
    png = encoded.getvalue()
    output_png.write_bytes(png)
    if len(png) <= 512 * 1024:
        with _TURNTABLE_LOCK:
            _TURNTABLE_FRAMES[key] = png
            if len(_TURNTABLE_FRAMES) > 16:
                _TURNTABLE_FRAMES.pop(next(iter(_TURNTABLE_FRAMES)))


def _render_triangles_thumbnail(triangles: Any, output_png: Path, *, size_px: int) -> None:
    import numpy as np

    triangles = np.asarray(triangles, dtype=float)
    if triangles.ndim != 3 or triangles.shape[1:] != (3, 3) or len(triangles) == 0:
        raise RuntimeError("Mesh is empty")
    finite_mask = np.isfinite(triangles).all(axis=(1, 2))
    triangles = triangles[finite_mask]
    if len(triangles) == 0:
        raise RuntimeError("Mesh is empty")

    edge_a = triangles[:, 1] - triangles[:, 0]
    edge_b = triangles[:, 2] - triangles[:, 0]
    face_normals = np.cross(edge_a, edge_b)
    norm_len = np.linalg.norm(face_normals, axis=1, keepdims=True)
    valid_mask = norm_len[:, 0] > 1e-9
    triangles = triangles[valid_mask]
    face_normals = face_normals[valid_mask]
    norm_len = norm_len[valid_mask]
    if len(triangles) == 0:
        raise RuntimeError("Mesh is empty")

    safe_size_px = max(96, int(size_px or THUMB_SIZE_PX))
    if _turntable_available():
        try:
            _render_turntable_frame(triangles, output_png, safe_size_px)
            return
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            app.logger.warning("Could not capture first turntable frame: %s", exc)

    # Development hosts without Studio's browser runtime can still generate previews.
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    from mpl_toolkits.mplot3d.art3d import Poly3DCollection

    fig = plt.figure(figsize=(safe_size_px / 100.0, safe_size_px / 100.0), dpi=100)
    ax = fig.add_subplot(111, projection="3d")
    fig.patch.set_facecolor("none")
    ax.set_facecolor("none")
    ax.set_axis_off()

    # Directional light similar to viewer; use smoothed per-face normals.
    light = np.array([0.25, 0.45, 0.85], dtype=float)
    light = light / np.linalg.norm(light)

    safe_normals = face_normals / np.maximum(norm_len, 1e-9)

    # Use abs(dot) to avoid random black patches from inconsistent winding,
    # add a soft ambient floor and slight gamma for "solid" look.
    intensity = np.clip(np.abs(safe_normals.dot(light)), 0.22, 1.0)
    intensity = np.power(intensity, 0.9)
    base_rgb = np.array([0.58, 0.70, 0.86], dtype=float)
    face_rgb = np.clip((0.38 + 0.62 * intensity[:, None]) * base_rgb, 0.0, 1.0)
    face_rgba = np.concatenate([face_rgb, np.ones((face_rgb.shape[0], 1), dtype=float)], axis=1)

    poly = Poly3DCollection(triangles, linewidths=0.0, antialiaseds=False)
    # Prefer average z-sort for better solidity in mplot3d (best-effort).
    try:
        poly.set_zsort("average")
    except Exception:
        pass
    poly.set_facecolor(face_rgba)
    poly.set_edgecolor((0.0, 0.0, 0.0, 0.0))
    ax.add_collection3d(poly)

    all_verts = triangles.reshape(-1, 3)
    mins = all_verts.min(axis=0)
    maxs = all_verts.max(axis=0)
    center = (mins + maxs) / 2.0
    span = float(max((maxs - mins).max(), 1e-8))
    half = span * 0.58
    ax.set_xlim(center[0] - half, center[0] + half)
    ax.set_ylim(center[1] - half, center[1] + half)
    ax.set_zlim(center[2] - half, center[2] + half)
    ax.view_init(elev=24, azim=-38)
    # All three limits have the same span. Applying model dimensions a
    # second time squashed flat parts and exaggerated the height of tall ones.
    ax.set_box_aspect((1.0, 1.0, 1.0))

    try:
        fig.tight_layout(pad=0.0)
        if Image is None or ImageOps is None:
            fig.savefig(str(output_png), dpi=100)
            return
        # The projected footprint varies considerably for flat and round models.
        # Fit the visible pixels to the same margin, keeping the transparent background.
        fig.set_dpi(175)
        fig.canvas.draw()
        image = Image.fromarray(np.asarray(fig.canvas.buffer_rgba()))
        area = image.getbbox()
        if not area:
            raise RuntimeError("Empty thumbnail")
        side = round(safe_size_px * .78)
        image = ImageOps.contain(image.crop(area), (side, side), method=Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", (safe_size_px, safe_size_px))
        canvas.alpha_composite(image, ((safe_size_px-image.width)//2, (safe_size_px-image.height)//2))
        canvas.save(output_png, format="PNG")
    finally:
        plt.close(fig)


def _binary_stl_triangle_count(stl_path: Path) -> Optional[int]:
    try:
        size = int(stl_path.stat().st_size)
        if size < 84:
            return None
        with stl_path.open("rb") as fh:
            header = fh.read(84)
        if len(header) < 84:
            return None
        count = int(struct.unpack("<I", header[80:84])[0])
        expected = 84 + (count * 50)
        if expected == size:
            return count
        if expected < size and (size - expected) <= 1024:
            return count
    except Exception:
        return None
    return None


def _sample_binary_stl_triangles(stl_path: Path, *, face_limit: int):
    import numpy as np

    total = _binary_stl_triangle_count(stl_path)
    if not total or total <= 0:
        raise ThumbnailSkipped("Thumbnail sprunget over: stor ASCII/ukendt STL kan ikke samples sikkert.")

    safe_limit = max(1000, int(face_limit or THUMB_FAST_RENDER_FACE_LIMIT))
    sample_count = min(int(total), safe_limit)
    if sample_count <= 0:
        raise RuntimeError("Mesh is empty")

    if sample_count == 1:
        indices = [0]
    else:
        max_index = int(total) - 1
        indices = [
            min(max_index, int(round((i * max_index) / float(sample_count - 1))))
            for i in range(sample_count)
        ]

    triangles = np.empty((len(indices), 3, 3), dtype=np.float32)
    written = 0
    with stl_path.open("rb") as fh:
        for tri_index in indices:
            try:
                fh.seek(84 + (int(tri_index) * 50) + 12)
                raw = fh.read(36)
            except Exception:
                continue
            if len(raw) != 36:
                continue
            triangles[written] = np.frombuffer(raw, dtype="<f4", count=9).reshape(3, 3)
            written += 1

    if written <= 0:
        raise RuntimeError("Mesh is empty")
    return triangles[:written]


def _render_large_stl_thumbnail(stl_path: Path, output_png: Path, *, size_px: int, face_limit: int) -> bool:
    if _binary_stl_triangle_count(stl_path) is None:
        return False
    sample_limit = max(1000, min(int(face_limit or THUMB_FAST_RENDER_FACE_LIMIT), THUMB_FAST_RENDER_FACE_LIMIT))
    triangles = _sample_binary_stl_triangles(stl_path, face_limit=sample_limit)
    _render_triangles_thumbnail(triangles, output_png, size_px=size_px)
    return True


def _render_mesh_thumbnail(mesh_path: Path, output_png: Path, *, size_px: int, face_limit: int) -> None:
    _ensure_mesh_render_source_within_limit(mesh_path, context="Thumbnail")

    import numpy as np

    mesh = _load_mesh_for_thumbnail(mesh_path)
    try:
        mesh.remove_degenerate_faces()
    except Exception:
        pass

    verts = mesh.vertices
    faces = mesh.faces

    safe_face_limit = max(1000, int(face_limit or THUMB_RENDER_FACE_LIMIT))
    if len(faces) > safe_face_limit:
        # Keep contiguous surface appearance instead of random sparse sampling.
        step = max(1, int(np.ceil(len(faces) / float(safe_face_limit))))
        faces = faces[::step]

    triangles = verts[faces]
    if mesh_path.suffix.lower() in {".glb", ".gltf"}:
        # Match the Y-up to Z-up rotation applied by the browser viewer.
        triangles = triangles[:, :, [0, 2, 1]]
        triangles[:, :, 1] *= -1
    _render_triangles_thumbnail(triangles, output_png, size_px=size_px)


def _generate_thumbnail_file(file_row: sqlite3.Row, *, detailed: bool = False) -> str:
    ext = str(file_row["ext"] or "").lower()
    file_id = int(file_row["id"])
    rel_name = _thumbnail_rel_name(file_id)
    thumb_path = _thumbnail_abs_path_from_rel(rel_name)

    source_path = file_disk_path(file_row)
    if not source_path.exists() or not source_path.is_file():
        raise RuntimeError("Source file missing on disk")

    THUMBS_DIR.mkdir(parents=True, exist_ok=True)
    temp_output = thumb_path.with_suffix(".tmp.png")
    if temp_output.exists():
        temp_output.unlink(missing_ok=True)

    render_source = source_path
    render_size_px = THUMB_SIZE_PX if detailed else THUMB_FAST_SIZE_PX
    render_face_limit = THUMB_RENDER_FACE_LIMIT if detailed else THUMB_FAST_RENDER_FACE_LIMIT
    with tempfile.TemporaryDirectory(prefix="thumb-", dir=str(DATA_DIR)) as tmp:
        tmp_dir = Path(tmp)
        if ext == ".3mf":
            # The slicer already wrote a preview for this exact plate. Reuse it
            # for print archives rather than rebuilding the source mesh.
            if _is_slice_output_ext(ext, source_path.name) and _write_3mf_embedded_thumbnail(
                source_path, temp_output, size_px=render_size_px
            ):
                temp_output.replace(thumb_path)
                return rel_name
            # Use the same lighting, camera and transparent canvas as STL. Keep a
            # vendor preview for sliced archives or projects without readable meshes.
            try:
                _render_mesh_thumbnail(source_path, temp_output, size_px=render_size_px, face_limit=render_face_limit)
            except Exception:
                if not _write_3mf_embedded_thumbnail(source_path, temp_output, size_px=render_size_px):
                    raise
            temp_output.replace(thumb_path)
            return rel_name
        if ext in {".lys", ".lyt"}:
            if _write_lys_embedded_thumbnail(source_path, temp_output, size_px=render_size_px):
                temp_output.replace(thumb_path)
                return rel_name
            raise RuntimeError("LYS/LYT preview.png not found")
        if ext == ".pwscene":
            if _write_pwscene_embedded_thumbnail(source_path, temp_output, size_px=render_size_px):
                temp_output.replace(thumb_path)
                return rel_name
            raise RuntimeError("PWSCENE preview image not found")

        if ext == ".stl" and _mesh_render_source_exceeds_limit(source_path):
            if _render_large_stl_thumbnail(
                source_path,
                temp_output,
                size_px=render_size_px,
                face_limit=render_face_limit,
            ):
                temp_output.replace(thumb_path)
                return rel_name

        _ensure_mesh_render_source_within_limit(source_path, context="Thumbnail")
        if ext in {".step", ".stp"}:
            converted_obj, convert_error = _convert_step_to_obj(source_path, tmp_dir)
            if not converted_obj:
                raise RuntimeError(f"STEP conversion failed: {convert_error}")
            render_source = converted_obj

        _render_mesh_thumbnail(
            render_source,
            temp_output,
            size_px=render_size_px,
            face_limit=render_face_limit,
        )

    temp_output.replace(thumb_path)
    return rel_name


def _thumbnail_cancel_mark(file_id: int) -> None:
    fid = int(file_id)
    with THUMB_CANCEL_LOCK:
        THUMB_CANCELLED_IDS.add(fid)


def _thumbnail_cancel_requested(file_id: int) -> bool:
    fid = int(file_id)
    with THUMB_CANCEL_LOCK:
        return fid in THUMB_CANCELLED_IDS


def _thumbnail_cancel_clear(file_id: int) -> None:
    fid = int(file_id)
    with THUMB_CANCEL_LOCK:
        THUMB_CANCELLED_IDS.discard(fid)


def _process_thumbnail_for_file_id(file_id: int) -> None:
    with closing(get_conn()) as conn:
        row = conn.execute("SELECT * FROM files WHERE id=?", (int(file_id),)).fetchone()

    if row is None:
        return

    ext = str(row["ext"] or "").lower()
    existing_rel = str(row["thumb_rel"] or "").strip()
    status_now = str(row["thumb_status"] or "none").strip().lower()
    if status_now == "cancelled":
        return

    if _thumbnail_cancel_requested(int(file_id)):
        _set_file_thumbnail_state(int(file_id), "cancelled", thumb_rel=existing_rel, error="")
        return

    if not _supports_thumbnail_for_ext(ext):
        if existing_rel:
            _safe_remove_thumbnail(existing_rel)
        _set_file_thumbnail_state(int(file_id), "none", thumb_rel="", error="")
        return

    _set_file_thumbnail_state(int(file_id), "processing", thumb_rel=existing_rel, error="")
    try:
        # A single full-resolution capture avoids starting a second browser and
        # briefly showing a mesh with sampled-out triangles for small uploads.
        complete = ext in {".stl", ".obj", ".3mf", ".glb", ".gltf"} and _turntable_available()
        rel_name = _generate_thumbnail_file(row, detailed=complete)
        if _thumbnail_cancel_requested(int(file_id)):
            if rel_name and rel_name != existing_rel:
                _safe_remove_thumbnail(rel_name)
            _set_file_thumbnail_state(int(file_id), "cancelled", thumb_rel=existing_rel, error="")
            return
        if existing_rel and existing_rel != rel_name:
            _safe_remove_thumbnail(existing_rel)
        _set_file_thumbnail_state(int(file_id), "ready", thumb_rel=rel_name, error="")
        try:
            is_large_stl = ext == ".stl" and _mesh_render_source_exceeds_limit(file_disk_path(row))
        except Exception:
            is_large_stl = False
        if not complete and not is_large_stl:
            enqueue_thumbnail_detail(int(file_id))
    except ThumbnailSkipped as exc:
        if _thumbnail_cancel_requested(int(file_id)):
            _set_file_thumbnail_state(int(file_id), "cancelled", thumb_rel=existing_rel, error="")
        else:
            _set_file_thumbnail_state(int(file_id), "skipped", thumb_rel=existing_rel, error=str(exc))
    except Exception as exc:
        if _thumbnail_cancel_requested(int(file_id)):
            _set_file_thumbnail_state(int(file_id), "cancelled", thumb_rel=existing_rel, error="")
        else:
            _set_file_thumbnail_state(int(file_id), "error", thumb_rel=existing_rel, error=str(exc))


def _thumbnail_worker_loop() -> None:
    while True:
        file_id = THUMB_QUEUE.get()
        fid = int(file_id)
        try:
            _process_thumbnail_for_file_id(fid)
        except Exception as exc:
            # Keep queue/state consistent even if unexpected worker errors happen.
            try:
                _set_file_thumbnail_state(fid, "error", error=f"thumbnail worker error: {exc}")
            except Exception:
                pass
        finally:
            with THUMB_QUEUE_LOCK:
                THUMB_QUEUED_IDS.discard(fid)
            _thumbnail_cancel_clear(fid)
            THUMB_QUEUE.task_done()


def _start_thumbnail_worker_if_needed() -> None:
    global THUMB_WORKER_STARTED
    with THUMB_WORKER_LOCK:
        if THUMB_WORKER_STARTED:
            return
        THUMB_WORKER_STARTED = True
    for i in range(THUMB_WORKER_COUNT):
        t = threading.Thread(
            target=_thumbnail_worker_loop,
            daemon=True,
            name=f"thumbnail-worker-{i + 1}",
        )
        t.start()


def _clean_thumbnail_defer_token(raw: Any) -> str:
    token = re.sub(r"[^a-zA-Z0-9_.:-]", "", str(raw or "").strip())
    return token[:120] or secrets.token_urlsafe(18)


def _prune_thumbnail_defer_tokens_locked(now_ts: Optional[float] = None) -> None:
    now_value = float(now_ts if now_ts is not None else time.time())
    cutoff = now_value - float(THUMB_DEFER_MAX_SECONDS)
    stale = [token for token, started_at in THUMB_DEFER_TOKENS.items() if float(started_at or 0.0) < cutoff]
    for token in stale:
        THUMB_DEFER_TOKENS.pop(token, None)


def thumbnails_deferred() -> bool:
    with THUMB_DEFER_LOCK:
        _prune_thumbnail_defer_tokens_locked()
        return bool(THUMB_DEFER_TOKENS)


def begin_thumbnail_defer(raw_token: Any = "") -> str:
    token = _clean_thumbnail_defer_token(raw_token)
    with THUMB_DEFER_LOCK:
        _prune_thumbnail_defer_tokens_locked()
        THUMB_DEFER_TOKENS[token] = time.time()
    return token


def finish_thumbnail_defer(raw_token: Any = "") -> None:
    token = str(raw_token or "").strip()
    with THUMB_DEFER_LOCK:
        if token:
            THUMB_DEFER_TOKENS.pop(token, None)
        else:
            THUMB_DEFER_TOKENS.clear()
        _prune_thumbnail_defer_tokens_locked()


def enqueue_thumbnail(file_id: int) -> None:
    if thumbnails_deferred():
        return
    fid = int(file_id)
    _thumbnail_cancel_clear(fid)
    with THUMB_QUEUE_LOCK:
        if fid in THUMB_QUEUED_IDS:
            return
        THUMB_QUEUED_IDS.add(fid)
    _start_thumbnail_worker_if_needed()
    THUMB_QUEUE.put(fid)


def enqueue_pending_thumbnails_if_ready(limit: int = 1000) -> int:
    if thumbnails_deferred():
        return 0
    safe_limit = max(1, min(5000, int(limit or 1000)))
    placeholders = ",".join("?" for _ in THUMBABLE_3D_EXTENSIONS)
    with closing(get_conn()) as conn:
        rows = conn.execute(
            f"""
            SELECT id
            FROM files
            WHERE lower(COALESCE(ext,'')) IN ({placeholders})
              AND lower(COALESCE(thumb_status,'')) NOT IN ('cancelled','skipped')
              AND (
                thumb_rel IS NULL
                OR TRIM(COALESCE(thumb_rel,'')) = ''
                OR lower(COALESCE(thumb_status,'')) IN ('queued','error')
              )
            ORDER BY uploaded_at ASC, id ASC
            LIMIT ?
            """,
            (*tuple(sorted(THUMBABLE_3D_EXTENSIONS)), safe_limit),
        ).fetchall()
    for row in rows:
        enqueue_thumbnail(int(row["id"]))
    return len(rows)


def _thumbnail_quick_queue_is_idle() -> bool:
    with THUMB_QUEUE_LOCK:
        return len(THUMB_QUEUED_IDS) == 0


def _wait_for_thumbnail_quick_queue_idle() -> None:
    while not _thumbnail_quick_queue_is_idle():
        time.sleep(0.35)


def _process_thumbnail_detail_for_file_id(file_id: int) -> None:
    fid = int(file_id)
    if _thumbnail_cancel_requested(fid):
        return

    with closing(get_conn()) as conn:
        row = conn.execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()

    if row is None:
        return

    ext = str(row["ext"] or "").lower()
    if not _supports_thumbnail_for_ext(ext):
        return

    status_now = str(row["thumb_status"] or "none").strip().lower()
    if status_now in {"cancelled", "error", "none"}:
        return

    existing_rel = str(row["thumb_rel"] or "").strip()
    if not existing_rel:
        return

    try:
        rel_name = _generate_thumbnail_file(row, detailed=True)
        if _thumbnail_cancel_requested(fid):
            return
        _set_file_thumbnail_state(fid, "ready", thumb_rel=rel_name, error="")
    except Exception:
        # Keep quick thumbnail even if detail pass fails.
        return


def _thumbnail_detail_worker_loop() -> None:
    while True:
        file_id = THUMB_DETAIL_QUEUE.get()
        fid = int(file_id)
        try:
            _wait_for_thumbnail_quick_queue_idle()
            _process_thumbnail_detail_for_file_id(fid)
        except Exception:
            pass
        finally:
            with THUMB_DETAIL_QUEUE_LOCK:
                THUMB_DETAIL_QUEUED_IDS.discard(fid)
            THUMB_DETAIL_QUEUE.task_done()


def _start_thumbnail_detail_worker_if_needed() -> None:
    global THUMB_DETAIL_WORKER_STARTED
    with THUMB_DETAIL_WORKER_LOCK:
        if THUMB_DETAIL_WORKER_STARTED:
            return
        THUMB_DETAIL_WORKER_STARTED = True
    t = threading.Thread(target=_thumbnail_detail_worker_loop, daemon=True, name="thumbnail-detail-worker")
    t.start()


def enqueue_thumbnail_detail(file_id: int) -> None:
    if not THUMB_DETAIL_PASS_ENABLED:
        return
    fid = int(file_id)
    with THUMB_DETAIL_QUEUE_LOCK:
        if fid in THUMB_DETAIL_QUEUED_IDS:
            return
        THUMB_DETAIL_QUEUED_IDS.add(fid)
    _start_thumbnail_detail_worker_if_needed()
    THUMB_DETAIL_QUEUE.put(fid)


def _serialize_zip_job_row(row: sqlite3.Row) -> dict:
    return {
        "id": int(row["id"]),
        "folder_path": str(row["folder_path"] or ""),
        "zip_name": str(row["zip_name"] or ""),
        "status": str(row["status"] or "queued"),
        "extracted_files": int(row["extracted_files"] or 0),
        "error": str(row["error"] or ""),
        "created_at": str(row["created_at"] or ""),
        "updated_at": str(row["updated_at"] or ""),
    }


def list_zip_jobs_for_folder(folder_path: str) -> list[dict]:
    folder = normalize_folder_path(folder_path)
    if not folder:
        return []

    with closing(get_conn()) as conn:
        rows = conn.execute(
            """
            SELECT *
            FROM zip_jobs
            WHERE folder_path=?
              AND lower(COALESCE(status,'')) IN ('queued', 'processing', 'error')
            ORDER BY id DESC
            LIMIT 25
            """,
            (folder,),
        ).fetchall()
    return [_serialize_zip_job_row(row) for row in rows]


def _create_zip_job(
    folder_path: str,
    zip_name: str,
    created_by: str,
    owner_user_id: Optional[int] = None,
    share_id: Optional[int] = None,
) -> int:
    folder = normalize_folder_path(folder_path)
    if not folder:
        raise ValueError("ZIP job kræver en målmappe")

    created = now_iso()
    with closing(get_conn()) as conn:
        cur = conn.execute(
            """
            INSERT INTO zip_jobs(
                folder_path, zip_name, status, extracted_files, error,
                owner_user_id, share_id, created_by, created_at, updated_at
            ) VALUES (?, ?, 'queued', 0, '', ?, ?, ?, ?, ?)
            """,
            (
                folder,
                str(zip_name or ""),
                int(owner_user_id) if owner_user_id else None,
                int(share_id) if share_id else None,
                str(created_by or ""),
                created,
                created,
            ),
        )
        job_id = int(cur.lastrowid or 0)
        _insert_activity_log_conn(
            conn,
            kind="zip",
            action="queued",
            message="ZIP upload modtaget og sat i kø",
            level="info",
            folder_path=folder,
            target=str(zip_name or f"zip-job-{job_id}"),
            actor=str(created_by or ""),
            job_id=job_id,
        )
        conn.commit()
        return job_id


def _set_zip_job_state(
    job_id: int,
    status: str,
    error: str = "",
    extracted_files: Optional[int] = None,
) -> None:
    jid = int(job_id)
    safe_status = str(status or "").strip().lower() or "queued"
    safe_error = str(error or "").strip()[:1000]
    updated_at = now_iso()

    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT folder_path, zip_name, status, error, created_by FROM zip_jobs WHERE id=?",
            (jid,),
        ).fetchone()
        prev_status = str(row["status"] or "").strip().lower() if row else ""
        prev_error = str(row["error"] or "").strip() if row else ""

        if extracted_files is None:
            conn.execute(
                """
                UPDATE zip_jobs
                SET status=?, error=?, updated_at=?
                WHERE id=?
                """,
                (safe_status, safe_error, updated_at, jid),
            )
        else:
            conn.execute(
                """
                UPDATE zip_jobs
                SET status=?, error=?, extracted_files=?, updated_at=?
                WHERE id=?
                """,
                (safe_status, safe_error, max(0, int(extracted_files)), updated_at, jid),
            )

        status_changed = prev_status != safe_status
        error_changed = bool(safe_error) and safe_error != prev_error
        if row is not None and (status_changed or error_changed):
            if safe_status == "processing":
                message = "ZIP udpakning startet"
            elif safe_status == "done":
                count_txt = f" ({max(0, int(extracted_files))} filer)" if extracted_files is not None else ""
                message = f"ZIP udpakning færdig{count_txt}"
            elif safe_status == "error":
                message = safe_error or "ZIP fejl"
            elif safe_status == "queued":
                message = "ZIP sat i kø"
            else:
                message = f"ZIP status: {safe_status}"

            _insert_activity_log_conn(
                conn,
                kind="zip",
                action=safe_status,
                message=message,
                level="error" if safe_status == "error" else "info",
                folder_path=str(row["folder_path"] or ""),
                target=str(row["zip_name"] or f"zip-job-{jid}"),
                actor=str(row["created_by"] or "system"),
                job_id=jid,
            )

        conn.commit()


def _process_zip_extract_job(payload: Dict[str, Any]) -> None:
    job_id = int(payload.get("job_id") or 0)
    zip_path_raw = payload.get("zip_path")
    zip_path = Path(str(zip_path_raw or "")).resolve()
    base_folder = normalize_folder_path(str(payload.get("base_folder") or ""))
    uploaded_by = str(payload.get("uploaded_by") or "")
    upload_client_id = str(payload.get("upload_client_id") or "").strip() or None
    zip_name = str(payload.get("zip_name") or "")
    try:
        last_modified_ms = int(payload.get("last_modified_ms") or 0)
    except Exception:
        last_modified_ms = 0

    _set_zip_job_state(job_id, "processing", "")
    extracted_count = 0
    err_text = ""
    try:
        extracted_count, _row, _created_folders = _extract_zip_upload(
            zip_path=zip_path,
            base_folder=base_folder,
            uploaded_by=uploaded_by,
            upload_client_id=upload_client_id,
            last_modified_ms=last_modified_ms,
            original_zip_name=zip_name,
        )
        if extracted_count <= 0:
            err_text = "ZIP indeholdt ingen gyldige filer."
            _set_zip_job_state(job_id, "error", err_text, extracted_files=0)
            return
        _set_zip_job_state(job_id, "done", "", extracted_files=extracted_count)
    except Exception as exc:
        _set_zip_job_state(job_id, "error", str(exc), extracted_files=extracted_count)
    finally:
        try:
            zip_path.unlink(missing_ok=True)
        except Exception:
            pass


def _zip_extract_worker_loop() -> None:
    while True:
        payload = ZIP_EXTRACT_QUEUE.get()
        try:
            if isinstance(payload, dict):
                _process_zip_extract_job(payload)
        except Exception as exc:
            try:
                job_id = int((payload or {}).get("job_id") or 0)
                if job_id > 0:
                    _set_zip_job_state(job_id, "error", f"zip worker error: {exc}")
            except Exception:
                pass
        finally:
            ZIP_EXTRACT_QUEUE.task_done()


def _start_zip_extract_worker_if_needed() -> None:
    global ZIP_EXTRACT_WORKER_STARTED
    with ZIP_EXTRACT_WORKER_LOCK:
        if ZIP_EXTRACT_WORKER_STARTED:
            return
        ZIP_EXTRACT_WORKER_STARTED = True
    t = threading.Thread(target=_zip_extract_worker_loop, daemon=True, name="zip-extract-worker")
    t.start()


def enqueue_zip_extract_job(payload: Dict[str, Any]) -> None:
    _start_zip_extract_worker_if_needed()
    ZIP_EXTRACT_QUEUE.put(dict(payload or {}))


def _bootstrap_thumbnail_queue() -> None:
    _start_thumbnail_worker_if_needed()
    placeholders = ",".join("?" for _ in THUMBABLE_3D_EXTENSIONS)
    if not placeholders:
        return

    sql = f"""
        SELECT id
        FROM files
        WHERE lower(COALESCE(ext,'')) IN ({placeholders})
          AND lower(COALESCE(thumb_status,'')) NOT IN ('cancelled','skipped')
          AND (thumb_rel IS NULL OR TRIM(thumb_rel)='' OR lower(COALESCE(thumb_status,'')) IN ('queued','processing','error'))
        ORDER BY id DESC
        LIMIT 2000
    """
    with closing(get_conn()) as conn:
        rows = conn.execute(sql, tuple(sorted(THUMBABLE_3D_EXTENSIONS))).fetchall()
    for row in rows:
        try:
            enqueue_thumbnail(int(row["id"]))
        except Exception:
            pass


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=SQLITE_TIMEOUT_SEC)
    conn.row_factory = sqlite3.Row
    # SQLite's lower() only handles ASCII. Match the file list for names such as Søren.
    conn.create_function("actor_identity", 1, _normalize_actor_identity, deterministic=True)
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute(f"PRAGMA busy_timeout={int(SQLITE_BUSY_TIMEOUT_MS)}")
    return conn


def _insert_activity_log_conn(
    conn: sqlite3.Connection,
    kind: str,
    action: str,
    message: str,
    level: str = "info",
    folder_path: str = "",
    target: str = "",
    actor: str = "",
    file_id: Optional[int] = None,
    job_id: Optional[int] = None,
) -> None:
    safe_level = str(level or "info").strip().lower() or "info"
    if safe_level not in {"info", "warn", "error"}:
        safe_level = "info"
    safe_kind = str(kind or "system").strip().lower() or "system"
    safe_action = str(action or "event").strip().lower() or "event"
    safe_message = str(message or "").strip()[:2000]
    safe_folder = normalize_folder_path(str(folder_path or ""))
    safe_target = str(target or "").strip()[:300]
    safe_actor = str(actor or "").strip()[:120]

    conn.execute(
        """
        INSERT INTO activity_logs(
            level, kind, action, target, folder_path, message, actor, file_id, job_id, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            safe_level,
            safe_kind,
            safe_action,
            safe_target,
            safe_folder,
            safe_message,
            safe_actor,
            int(file_id) if file_id else None,
            int(job_id) if job_id else None,
            now_iso(),
        ),
    )


def log_activity(
    kind: str,
    action: str,
    message: str,
    level: str = "info",
    folder_path: str = "",
    target: str = "",
    actor: str = "",
    file_id: Optional[int] = None,
    job_id: Optional[int] = None,
) -> None:
    try:
        with closing(get_conn()) as conn:
            _insert_activity_log_conn(
                conn,
                kind=kind,
                action=action,
                message=message,
                level=level,
                folder_path=folder_path,
                target=target,
                actor=actor,
                file_id=file_id,
                job_id=job_id,
            )
            conn.commit()
    except Exception:
        pass


def init_db() -> None:
    with closing(get_conn()) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS user_filaments (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                name TEXT NOT NULL, payload TEXT NOT NULL, revision TEXT NOT NULL,
                PRIMARY KEY (user_id, name)
            );
            CREATE TABLE IF NOT EXISTS lan_printers (
                serial TEXT PRIMARY KEY, model TEXT NOT NULL, config BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS lan_print_plans (
                serial TEXT PRIMARY KEY REFERENCES lan_printers(serial) ON DELETE CASCADE,
                token TEXT NOT NULL, owner INTEGER NOT NULL, digest TEXT NOT NULL,
                expires INTEGER NOT NULL, slots TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS slice_artifacts (
                file_id INTEGER PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
                sha256 TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS bambu_calibrations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                printer TEXT NOT NULL, side TEXT NOT NULL, diameter TEXT NOT NULL,
                recorded INTEGER NOT NULL, readings TEXT NOT NULL,
                UNIQUE (owner, printer, side, diameter)
            );
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                first_name TEXT NOT NULL DEFAULT '',
                last_initial TEXT NOT NULL DEFAULT '',
                language TEXT NOT NULL DEFAULT 'da',
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user',
                home_folder TEXT UNIQUE NOT NULL,
                sms_enabled INTEGER NOT NULL DEFAULT 0,
                sms_phone_country_code TEXT,
                sms_phone_number TEXT,
                sms_setup_prompted INTEGER NOT NULL DEFAULT 0,
                sms_phone_verified INTEGER NOT NULL DEFAULT 0,
                sms_verification_code_hash TEXT,
                sms_verification_expires_at TEXT,
                sms_verification_country_code TEXT,
                sms_verification_phone_number TEXT,
                app_onboarding_seen_v1 INTEGER NOT NULL DEFAULT 0,
                app_onboarding_enabled INTEGER NOT NULL DEFAULT 1,
                slice_last_selection_json TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS user_folder_access (
                user_id INTEGER NOT NULL,
                folder_path TEXT NOT NULL,
                permission TEXT NOT NULL DEFAULT 'view',
                created_at TEXT NOT NULL,
                PRIMARY KEY (user_id, folder_path),
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS profile_signup_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                token_hash TEXT UNIQUE NOT NULL,
                token_plain TEXT,
                revoked INTEGER NOT NULL DEFAULT 0,
                created_by_user_id INTEGER,
                created_by TEXT,
                created_at TEXT NOT NULL,
                used_at TEXT,
                used_request_id INTEGER,
                FOREIGN KEY(created_by_user_id) REFERENCES users(id) ON DELETE SET NULL
            );
            CREATE INDEX IF NOT EXISTS idx_profile_signup_links_created ON profile_signup_links(created_at DESC, id DESC);

            CREATE TABLE IF NOT EXISTS profile_signup_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                link_id INTEGER NOT NULL UNIQUE,
                username TEXT NOT NULL,
                first_name TEXT NOT NULL,
                last_initial TEXT NOT NULL DEFAULT '',
                language TEXT NOT NULL DEFAULT 'da',
                password_hash TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                decided_by_user_id INTEGER,
                decided_by TEXT,
                decided_at TEXT,
                FOREIGN KEY(link_id) REFERENCES profile_signup_links(id) ON DELETE CASCADE,
                FOREIGN KEY(decided_by_user_id) REFERENCES users(id) ON DELETE SET NULL
            );
            CREATE INDEX IF NOT EXISTS idx_profile_signup_requests_status ON profile_signup_requests(status, created_at DESC, id DESC);

            CREATE TABLE IF NOT EXISTS folders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                folder_path TEXT UNIQUE NOT NULL,
                owner_user_id INTEGER,
                folder_kind TEXT NOT NULL DEFAULT 'user',
                preview_file_ids_json TEXT NOT NULL DEFAULT '',
                preview_locked_at TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY(owner_user_id) REFERENCES users(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                folder_path TEXT NOT NULL,
                rel_path TEXT UNIQUE NOT NULL,
                filename TEXT NOT NULL,
                ext TEXT,
                mime_type TEXT,
                file_size INTEGER,
                uploaded_by TEXT,
                uploaded_at TEXT NOT NULL,
                note TEXT,
                quantity INTEGER DEFAULT 1,
                scale_up_enabled INTEGER NOT NULL DEFAULT 0,
                scale_up_value TEXT NOT NULL DEFAULT '',
                scale_up_unit TEXT NOT NULL DEFAULT '%',
                printed INTEGER NOT NULL DEFAULT 0,
                printed_at TEXT,
                printed_by TEXT,
                slice_status TEXT DEFAULT 'none',
                slice_job_id TEXT,
                slice_error TEXT,
                slice_updated_at TEXT,
                upload_client_id TEXT,
                thumb_rel TEXT,
                thumb_status TEXT DEFAULT 'none',
                thumb_error TEXT,
                thumb_updated_at TEXT,
                external_url TEXT,
                external_source TEXT,
                external_title TEXT,
                external_cover_url TEXT,
                external_payload_json TEXT,
                model_link_url TEXT,
                model_link_source TEXT,
                model_link_title TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_files_folder ON files(folder_path);
            CREATE INDEX IF NOT EXISTS idx_files_uploaded_at ON files(uploaded_at DESC);
            CREATE INDEX IF NOT EXISTS idx_files_upload_client_id ON files(upload_client_id);

            CREATE TABLE IF NOT EXISTS user_file_seen (
                user_id INTEGER NOT NULL,
                file_id INTEGER NOT NULL,
                seen_at TEXT NOT NULL,
                PRIMARY KEY (user_id, file_id),
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY(file_id) REFERENCES files(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_user_file_seen_user_seen_at ON user_file_seen(user_id, seen_at DESC, file_id DESC);

            CREATE TABLE IF NOT EXISTS file_attachments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                file_id INTEGER NOT NULL,
                rel_name TEXT UNIQUE NOT NULL,
                original_name TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                file_size INTEGER NOT NULL DEFAULT 0,
                uploaded_by TEXT,
                uploaded_at TEXT NOT NULL,
                FOREIGN KEY(file_id) REFERENCES files(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_file_attachments_file ON file_attachments(file_id, uploaded_at DESC, id DESC);

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            );

            CREATE TABLE IF NOT EXISTS tracking_shipments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                carrier TEXT NOT NULL DEFAULT 'bring',
                tracking_number TEXT UNIQUE NOT NULL,
                status TEXT,
                status_code TEXT,
                summary TEXT,
                last_event_at TEXT,
                last_event_text TEXT,
                last_event_location TEXT,
                events_json TEXT,
                tracking_url TEXT,
                source TEXT,
                error TEXT,
                target_username TEXT NOT NULL DEFAULT '',
                created_by TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_checked_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_tracking_shipments_updated ON tracking_shipments(updated_at DESC, id DESC);

            CREATE TABLE IF NOT EXISTS tracking_share_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tracking_id INTEGER NOT NULL UNIQUE,
                token_hash TEXT UNIQUE NOT NULL,
                token_plain TEXT,
                created_by TEXT,
                created_at TEXT NOT NULL,
                last_used_at TEXT,
                FOREIGN KEY(tracking_id) REFERENCES tracking_shipments(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_tracking_share_links_token ON tracking_share_links(token_hash);

            CREATE TABLE IF NOT EXISTS zip_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                folder_path TEXT NOT NULL,
                zip_name TEXT,
                status TEXT NOT NULL DEFAULT 'queued',
                extracted_files INTEGER NOT NULL DEFAULT 0,
                error TEXT,
                owner_user_id INTEGER,
                share_id INTEGER,
                created_by TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_zip_jobs_folder_status ON zip_jobs(folder_path, status, id DESC);

            CREATE TABLE IF NOT EXISTS activity_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                level TEXT NOT NULL DEFAULT 'info',
                kind TEXT NOT NULL,
                action TEXT NOT NULL,
                target TEXT,
                folder_path TEXT,
                message TEXT,
                actor TEXT,
                file_id INTEGER,
                job_id INTEGER,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_activity_logs_created ON activity_logs(created_at DESC, id DESC);
            CREATE INDEX IF NOT EXISTS idx_activity_logs_kind ON activity_logs(kind, action, id DESC);

            CREATE TABLE IF NOT EXISTS rejected_file_types (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ext TEXT NOT NULL,
                filename TEXT NOT NULL,
                context TEXT NOT NULL,
                reason TEXT NOT NULL,
                folder_path TEXT,
                actor TEXT,
                source TEXT NOT NULL DEFAULT 'server',
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_rejected_file_types_ext ON rejected_file_types(ext, id DESC);
            CREATE INDEX IF NOT EXISTS idx_rejected_file_types_created ON rejected_file_types(created_at DESC, id DESC);

            CREATE TABLE IF NOT EXISTS print_ready_projects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_user_id INTEGER NOT NULL,
                owner_username TEXT NOT NULL,
                owner_home_folder TEXT NOT NULL,
                title TEXT NOT NULL,
                selected_summary TEXT,
                status TEXT NOT NULL DEFAULT 'ready',
                project_files_folder_path TEXT NOT NULL DEFAULT '',
                created_by TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY(owner_user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_print_ready_projects_created ON print_ready_projects(created_at DESC, id DESC);
            CREATE INDEX IF NOT EXISTS idx_print_ready_projects_owner ON print_ready_projects(owner_user_id, id DESC);

            CREATE TABLE IF NOT EXISTS print_ready_project_files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id INTEGER NOT NULL,
                file_id INTEGER NOT NULL,
                folder_path TEXT NOT NULL,
                rel_path TEXT NOT NULL,
                display_path TEXT NOT NULL,
                filename TEXT NOT NULL,
                note TEXT,
                quantity INTEGER NOT NULL DEFAULT 1,
                printed_quantity INTEGER NOT NULL DEFAULT 0,
                scale_up_enabled INTEGER NOT NULL DEFAULT 0,
                scale_up_value TEXT NOT NULL DEFAULT '',
                scale_up_unit TEXT NOT NULL DEFAULT '%',
                file_size INTEGER NOT NULL DEFAULT 0,
                sort_order INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY(project_id) REFERENCES print_ready_projects(id) ON DELETE CASCADE,
                FOREIGN KEY(file_id) REFERENCES files(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_print_ready_project_files_project ON print_ready_project_files(project_id, sort_order, id);
            CREATE INDEX IF NOT EXISTS idx_print_ready_project_files_file ON print_ready_project_files(file_id);

            CREATE TABLE IF NOT EXISTS print_ready_project_assets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id INTEGER NOT NULL,
                file_id INTEGER,
                rel_name TEXT NOT NULL,
                original_name TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                file_size INTEGER NOT NULL DEFAULT 0,
                uploaded_by TEXT NOT NULL,
                uploaded_at TEXT NOT NULL,
                FOREIGN KEY(project_id) REFERENCES print_ready_projects(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_print_ready_project_assets_project ON print_ready_project_assets(project_id, uploaded_at DESC, id DESC);

            CREATE TABLE IF NOT EXISTS share_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                token_hash TEXT UNIQUE NOT NULL,
                token_plain TEXT,
                share_name TEXT,
                folder_path TEXT NOT NULL,
                permission TEXT NOT NULL DEFAULT 'view',
                expires_at TEXT,
                revoked INTEGER NOT NULL DEFAULT 0,
                use_external_base_url INTEGER NOT NULL DEFAULT 0,
                project_id INTEGER,
                file_ids_json TEXT,
                printed_only INTEGER NOT NULL DEFAULT 0,
                password_hash TEXT,
                require_visitor_name INTEGER NOT NULL DEFAULT 0,
                created_by_user_id INTEGER,
                created_at TEXT NOT NULL,
                last_used_at TEXT,
                FOREIGN KEY(created_by_user_id) REFERENCES users(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS share_link_folders (
                share_id INTEGER NOT NULL,
                folder_path TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (share_id, folder_path),
                FOREIGN KEY(share_id) REFERENCES share_links(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_share_link_folders_share ON share_link_folders(share_id);
            """
        )

        dns_row = conn.execute("SELECT value FROM settings WHERE key='external_base_url'").fetchone()
        if dns_row is None:
            conn.execute(
                "INSERT INTO settings(key, value) VALUES('external_base_url', '')"
            )

        file_cols = [r[1] for r in conn.execute("PRAGMA table_info(files)").fetchall()]
        if "thumb_rel" not in file_cols:
            conn.execute("ALTER TABLE files ADD COLUMN thumb_rel TEXT")
        if "thumb_status" not in file_cols:
            conn.execute("ALTER TABLE files ADD COLUMN thumb_status TEXT DEFAULT 'none'")
        if "thumb_error" not in file_cols:
            conn.execute("ALTER TABLE files ADD COLUMN thumb_error TEXT")
        if "thumb_updated_at" not in file_cols:
            conn.execute("ALTER TABLE files ADD COLUMN thumb_updated_at TEXT")
        if "external_url" not in file_cols:
            conn.execute("ALTER TABLE files ADD COLUMN external_url TEXT")
        if "external_source" not in file_cols:
            conn.execute("ALTER TABLE files ADD COLUMN external_source TEXT")
        if "external_title" not in file_cols:
            conn.execute("ALTER TABLE files ADD COLUMN external_title TEXT")
        if "external_cover_url" not in file_cols:
            conn.execute("ALTER TABLE files ADD COLUMN external_cover_url TEXT")
        if "external_payload_json" not in file_cols:
            conn.execute("ALTER TABLE files ADD COLUMN external_payload_json TEXT")
        if "model_link_url" not in file_cols:
            conn.execute("ALTER TABLE files ADD COLUMN model_link_url TEXT")
        if "model_link_source" not in file_cols:
            conn.execute("ALTER TABLE files ADD COLUMN model_link_source TEXT")
        if "model_link_title" not in file_cols:
            conn.execute("ALTER TABLE files ADD COLUMN model_link_title TEXT")
        if "printed" not in file_cols:
            conn.execute("ALTER TABLE files ADD COLUMN printed INTEGER NOT NULL DEFAULT 0")
        if "printed_at" not in file_cols:
            conn.execute("ALTER TABLE files ADD COLUMN printed_at TEXT")
        if "printed_by" not in file_cols:
            conn.execute("ALTER TABLE files ADD COLUMN printed_by TEXT")
        if "slice_status" not in file_cols:
            conn.execute("ALTER TABLE files ADD COLUMN slice_status TEXT DEFAULT 'none'")
        _init_slice_jobs(conn)
        printer_store.init(conn)
        if "slice_job_id" not in file_cols:
            conn.execute("ALTER TABLE files ADD COLUMN slice_job_id TEXT")
        if "slice_error" not in file_cols:
            conn.execute("ALTER TABLE files ADD COLUMN slice_error TEXT")
        if "slice_updated_at" not in file_cols:
            conn.execute("ALTER TABLE files ADD COLUMN slice_updated_at TEXT")
        if "scale_up_enabled" not in file_cols:
            conn.execute("ALTER TABLE files ADD COLUMN scale_up_enabled INTEGER NOT NULL DEFAULT 0")
        if "scale_up_value" not in file_cols:
            conn.execute("ALTER TABLE files ADD COLUMN scale_up_value TEXT NOT NULL DEFAULT ''")
        if "scale_up_unit" not in file_cols:
            conn.execute("ALTER TABLE files ADD COLUMN scale_up_unit TEXT NOT NULL DEFAULT '%'")
        conn.execute(
            "UPDATE files SET thumb_status='none' WHERE thumb_status IS NULL OR TRIM(thumb_status)=''"
        )
        conn.execute("UPDATE files SET printed=0 WHERE printed IS NULL")
        conn.execute("UPDATE files SET scale_up_enabled=0 WHERE scale_up_enabled IS NULL")
        conn.execute("UPDATE files SET scale_up_value='' WHERE scale_up_value IS NULL")
        conn.execute("UPDATE files SET scale_up_unit='%' WHERE scale_up_unit IS NULL OR TRIM(scale_up_unit)=''")
        conn.execute(
            "UPDATE files SET slice_status='none' WHERE slice_status IS NULL OR TRIM(slice_status)=''"
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_files_thumb_status ON files(thumb_status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_files_printed ON files(printed)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_files_slice_status ON files(slice_status)")

        folder_cols = [r[1] for r in conn.execute("PRAGMA table_info(folders)").fetchall()]
        if "folder_kind" not in folder_cols:
            conn.execute("ALTER TABLE folders ADD COLUMN folder_kind TEXT NOT NULL DEFAULT 'user'")
        if "preview_file_ids_json" not in folder_cols:
            conn.execute("ALTER TABLE folders ADD COLUMN preview_file_ids_json TEXT NOT NULL DEFAULT ''")
        if "preview_locked_at" not in folder_cols:
            conn.execute("ALTER TABLE folders ADD COLUMN preview_locked_at TEXT")
        conn.execute(
            "UPDATE folders SET folder_kind='user' WHERE folder_kind IS NULL OR TRIM(folder_kind)=''"
        )
        conn.execute("UPDATE folders SET preview_file_ids_json='' WHERE preview_file_ids_json IS NULL")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_folders_kind ON folders(folder_kind)")

        user_cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
        if "first_name" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN first_name TEXT NOT NULL DEFAULT ''")
            user_cols.append("first_name")
        if "last_initial" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN last_initial TEXT NOT NULL DEFAULT ''")
            user_cols.append("last_initial")
        if "language" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN language TEXT NOT NULL DEFAULT 'da'")
            user_cols.append("language")
        if "updated_at" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN updated_at TEXT")
            user_cols.append("updated_at")
        if "sms_enabled" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN sms_enabled INTEGER NOT NULL DEFAULT 0")
        if "sms_phone_country_code" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN sms_phone_country_code TEXT")
        if "sms_phone_number" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN sms_phone_number TEXT")
        if "sms_setup_prompted" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN sms_setup_prompted INTEGER NOT NULL DEFAULT 0")
            conn.execute("UPDATE users SET sms_setup_prompted=1")
        if "sms_phone_verified" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN sms_phone_verified INTEGER NOT NULL DEFAULT 0")
        if "sms_verification_code_hash" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN sms_verification_code_hash TEXT")
        if "sms_verification_expires_at" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN sms_verification_expires_at TEXT")
        if "sms_verification_country_code" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN sms_verification_country_code TEXT")
        if "sms_verification_phone_number" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN sms_verification_phone_number TEXT")
        conn.execute("UPDATE users SET sms_enabled=0 WHERE sms_enabled IS NULL")
        conn.execute("UPDATE users SET sms_setup_prompted=0 WHERE sms_setup_prompted IS NULL")
        conn.execute("UPDATE users SET sms_phone_verified=0 WHERE sms_phone_verified IS NULL")
        conn.execute(
            "UPDATE users SET sms_phone_country_code=? WHERE sms_phone_country_code IS NULL OR TRIM(sms_phone_country_code)=''",
            (_normalize_sms_country_code(DEFAULT_SMS_COUNTRY_CODE, default="+45", strict=False),),
        )
        conn.execute("UPDATE users SET sms_phone_number='' WHERE sms_phone_number IS NULL")
        conn.execute(
            """
            UPDATE users
            SET language='da'
            WHERE language IS NULL
               OR TRIM(language)=''
               OR lower(language) NOT IN ('da', 'en', 'fr')
            """
        )

        tracking_cols = [r[1] for r in conn.execute("PRAGMA table_info(tracking_shipments)").fetchall()]
        if "target_username" not in tracking_cols:
            conn.execute("ALTER TABLE tracking_shipments ADD COLUMN target_username TEXT NOT NULL DEFAULT ''")
        conn.execute("UPDATE tracking_shipments SET target_username='' WHERE target_username IS NULL")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tracking_shipments_target_username ON tracking_shipments(target_username, id DESC)")

        # Generic app onboarding flag (first-login guide)
        if "app_onboarding_seen_v1" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN app_onboarding_seen_v1 INTEGER NOT NULL DEFAULT 0")
        if "app_onboarding_enabled" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN app_onboarding_enabled INTEGER NOT NULL DEFAULT 1")
            # Preserve current behavior for existing users: if the old one-time guide
            # was already seen, keep auto-show disabled until user opts in.
            conn.execute(
                """
                UPDATE users
                SET app_onboarding_enabled=CASE WHEN COALESCE(app_onboarding_seen_v1,0)=1 THEN 0 ELSE 1 END
                """
            )
        conn.execute("UPDATE users SET app_onboarding_seen_v1=COALESCE(app_onboarding_seen_v1, 0)")
        conn.execute("UPDATE users SET app_onboarding_enabled=COALESCE(app_onboarding_enabled, 1)")
        if "slice_last_selection_json" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN slice_last_selection_json TEXT NOT NULL DEFAULT ''")
        conn.execute("UPDATE users SET slice_last_selection_json='' WHERE slice_last_selection_json IS NULL")

        signup_request_cols = [r[1] for r in conn.execute("PRAGMA table_info(profile_signup_requests)").fetchall()]
        if "last_initial" not in signup_request_cols:
            conn.execute("ALTER TABLE profile_signup_requests ADD COLUMN last_initial TEXT NOT NULL DEFAULT ''")
            signup_request_cols.append("last_initial")
        if "language" not in signup_request_cols:
            conn.execute("ALTER TABLE profile_signup_requests ADD COLUMN language TEXT NOT NULL DEFAULT 'da'")
            signup_request_cols.append("language")
        conn.execute(
            """
            UPDATE profile_signup_requests
            SET language='da'
            WHERE language IS NULL
               OR TRIM(language)=''
               OR lower(language) NOT IN ('da', 'en', 'fr')
            """
        )
        if "last_name" in signup_request_cols:
            conn.execute("UPDATE profile_signup_requests SET last_name='' WHERE last_name IS NOT NULL AND TRIM(last_name)<>''")

        project_cols = [r[1] for r in conn.execute("PRAGMA table_info(print_ready_projects)").fetchall()]
        if "owner_home_folder" not in project_cols:
            conn.execute("ALTER TABLE print_ready_projects ADD COLUMN owner_home_folder TEXT NOT NULL DEFAULT ''")
        if "selected_summary" not in project_cols:
            conn.execute("ALTER TABLE print_ready_projects ADD COLUMN selected_summary TEXT")
        if "status" not in project_cols:
            conn.execute("ALTER TABLE print_ready_projects ADD COLUMN status TEXT NOT NULL DEFAULT 'ready'")
        if "project_files_folder_path" not in project_cols:
            conn.execute("ALTER TABLE print_ready_projects ADD COLUMN project_files_folder_path TEXT NOT NULL DEFAULT ''")
        conn.execute(
            "UPDATE print_ready_projects SET status='ready' WHERE status IS NULL OR TRIM(status)=''"
        )

        project_file_cols = [r[1] for r in conn.execute("PRAGMA table_info(print_ready_project_files)").fetchall()]
        if "display_path" not in project_file_cols:
            conn.execute("ALTER TABLE print_ready_project_files ADD COLUMN display_path TEXT NOT NULL DEFAULT ''")
        if "sort_order" not in project_file_cols:
            conn.execute("ALTER TABLE print_ready_project_files ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0")
        if "printed_quantity" not in project_file_cols:
            conn.execute("ALTER TABLE print_ready_project_files ADD COLUMN printed_quantity INTEGER NOT NULL DEFAULT 0")
            conn.execute(
                """
                UPDATE print_ready_project_files
                SET printed_quantity = CASE
                    WHEN COALESCE((SELECT printed FROM files WHERE files.id = print_ready_project_files.file_id), 0) = 1
                        THEN MAX(1, COALESCE(quantity, 1))
                    ELSE 0
                END
                """
            )
        if "scale_up_enabled" not in project_file_cols:
            conn.execute("ALTER TABLE print_ready_project_files ADD COLUMN scale_up_enabled INTEGER NOT NULL DEFAULT 0")
        if "scale_up_value" not in project_file_cols:
            conn.execute("ALTER TABLE print_ready_project_files ADD COLUMN scale_up_value TEXT NOT NULL DEFAULT ''")
        if "scale_up_unit" not in project_file_cols:
            conn.execute("ALTER TABLE print_ready_project_files ADD COLUMN scale_up_unit TEXT NOT NULL DEFAULT '%'")
        conn.execute(
            "UPDATE print_ready_project_files SET scale_up_enabled=0 WHERE scale_up_enabled IS NULL"
        )
        conn.execute(
            "UPDATE print_ready_project_files SET scale_up_value='' WHERE scale_up_value IS NULL"
        )
        conn.execute(
            "UPDATE print_ready_project_files SET scale_up_unit='%' WHERE scale_up_unit IS NULL OR TRIM(scale_up_unit)=''"
        )
        conn.execute(
            """
            UPDATE print_ready_project_files
            SET printed_quantity = MAX(
                0,
                MIN(COALESCE(printed_quantity, 0), MAX(1, COALESCE(quantity, 1)))
            )
            """
        )

        project_asset_cols = [r[1] for r in conn.execute("PRAGMA table_info(print_ready_project_assets)").fetchall()]
        if "file_id" not in project_asset_cols:
            conn.execute("ALTER TABLE print_ready_project_assets ADD COLUMN file_id INTEGER")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_print_ready_project_assets_file ON print_ready_project_assets(file_id)")

        share_cols = [r[1] for r in conn.execute("PRAGMA table_info(share_links)").fetchall()]
        if "project_id" not in share_cols:
            conn.execute("ALTER TABLE share_links ADD COLUMN project_id INTEGER")
        if "file_ids_json" not in share_cols:
            conn.execute("ALTER TABLE share_links ADD COLUMN file_ids_json TEXT")
        if "printed_only" not in share_cols:
            conn.execute("ALTER TABLE share_links ADD COLUMN printed_only INTEGER NOT NULL DEFAULT 0")
        conn.execute("UPDATE share_links SET printed_only=0 WHERE printed_only IS NULL")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_share_links_project ON share_links(project_id)")
        conn.commit()


@dataclass
class User(UserMixin):
    id: int
    username: str
    first_name: str
    last_initial: str
    language: str
    role: str
    home_folder: str

    @property
    def is_admin(self) -> bool:
        return str(self.role or "").lower() == "admin"


def row_to_user(row: Optional[sqlite3.Row]) -> Optional[User]:
    if row is None:
        return None
    keys = set(row.keys())
    first_name = str(row["first_name"] or "") if "first_name" in keys else ""
    last_initial = str(row["last_initial"] or "") if "last_initial" in keys else ""
    language = normalize_user_language(row["language"] if "language" in keys else DEFAULT_USER_LANGUAGE)
    return User(
        id=int(row["id"]),
        username=str(row["username"]),
        first_name=first_name,
        last_initial=last_initial,
        language=language,
        role=str(row["role"] or "user"),
        home_folder=normalize_folder_path(str(row["home_folder"] or "")),
    )


def users_count() -> int:
    with closing(get_conn()) as conn:
        row = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()
        return int(row["c"] if row else 0)


def get_setting(key: str, default: str = "") -> str:
    with closing(get_conn()) as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return str(row["value"] if row and row["value"] is not None else default)


def set_setting(key: str, value: str) -> None:
    with closing(get_conn()) as conn:
        conn.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(key), str(value)),
        )
        conn.commit()


def _tracking_events_from_json(value: Any) -> list[dict[str, Any]]:
    try:
        parsed = json.loads(str(value or "[]"))
    except Exception:
        return []
    if not isinstance(parsed, list):
        return []
    return [item for item in parsed if isinstance(item, dict)][:30]


def _tracking_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "carrier": str(row["carrier"] or "bring"),
        "tracking_number": str(row["tracking_number"] or ""),
        "status": str(row["status"] or ""),
        "status_code": str(row["status_code"] or ""),
        "summary": str(row["summary"] or ""),
        "last_event_at": str(row["last_event_at"] or ""),
        "last_event_text": str(row["last_event_text"] or ""),
        "last_event_location": str(row["last_event_location"] or ""),
        "events": _tracking_events_from_json(row["events_json"]),
        "tracking_url": str(row["tracking_url"] or ""),
        "source": str(row["source"] or ""),
        "error": str(row["error"] or ""),
        "target_username": str(row["target_username"] or ""),
        "created_by": str(row["created_by"] or ""),
        "created_at": str(row["created_at"] or ""),
        "updated_at": str(row["updated_at"] or ""),
        "last_checked_at": str(row["last_checked_at"] or ""),
    }


def _tracking_error_result(tracking_number: str, exc: Exception) -> TrackingLookupResult:
    return TrackingLookupResult(
        carrier="tracking",
        tracking_number=str(tracking_number or ""),
        status="Fejl ved opdatering",
        tracking_url="",
        source="fjord3d",
        error=str(exc)[:260] or "Kunne ikke opdatere tracking",
    )


def _tracking_log_message(prefix: str, item: dict[str, Any]) -> tuple[str, str]:
    number = str((item or {}).get("tracking_number") or "").strip()
    status = str((item or {}).get("status") or "").strip()
    source = str((item or {}).get("source") or "").strip()
    error = str((item or {}).get("error") or "").strip()
    parts = [prefix]
    if number:
        parts.append(number)
    if status:
        parts.append(f"status: {status}")
    if source:
        parts.append(f"kilde: {source}")
    if error:
        parts.append(f"fejl: {error}")
    return " - ".join(parts), ("warn" if error else "info")


def _cleanup_upload_temp_file(upload: Any) -> None:
    if upload is None:
        return
    stream = getattr(upload, "stream", None)
    stream_name = str(getattr(stream, "name", "") or "").strip()

    try:
        upload.close()
    except Exception:
        pass

    if not stream_name:
        return

    try:
        temp_path = Path(stream_name).resolve()
        temp_root = Path(tempfile.gettempdir()).resolve()
    except Exception:
        return

    if temp_path == temp_root or temp_root not in temp_path.parents:
        return

    try:
        if temp_path.exists() and temp_path.is_file():
            temp_path.unlink(missing_ok=True)
    except Exception:
        pass


def _normalize_tracking_share_translate_lang(value: Any) -> str:
    lang = str(value or "").strip().lower()
    if lang in TRACKING_SHARE_TRANSLATE_LANGS:
        return lang
    return "da"


def _normalize_tracking_share_translate_text(value: Any) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text:
        return ""
    if len(text) > TRACKING_SHARE_TRANSLATE_MAX_TEXT_LEN:
        return text[:TRACKING_SHARE_TRANSLATE_MAX_TEXT_LEN].strip()
    return text


def _should_translate_tracking_share_text(text: str) -> bool:
    value = str(text or "").strip()
    if not value or value == "-":
        return False
    if re.fullmatch(r"[0-9\s:.,/\\\-+()]+", value):
        return False
    return True


def _translate_tracking_share_text_via_google(text: str, target_lang: str) -> str:
    source_text = str(text or "").strip()
    if not source_text:
        return ""
    if target_lang == "da":
        return source_text

    query = urllib_parse.urlencode(
        {
            "client": "gtx",
            "sl": "auto",
            "tl": target_lang,
            "dt": "t",
            "q": source_text,
        }
    )
    req = urllib_request.Request(
        f"{TRACKING_SHARE_TRANSLATE_URL}?{query}",
        method="GET",
        headers={
            "Accept": "application/json,text/plain,*/*",
            "User-Agent": "fjord3d-tracking/1.0",
        },
    )
    try:
        with urllib_request.urlopen(req, timeout=TRACKING_SHARE_TRANSLATE_TIMEOUT_SEC) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except Exception:
        return source_text

    try:
        payload = json.loads(raw or "[]")
    except Exception:
        return source_text

    if not isinstance(payload, list) or not payload or not isinstance(payload[0], list):
        return source_text

    translated_parts: list[str] = []
    for chunk in payload[0]:
        if not isinstance(chunk, list) or not chunk:
            continue
        translated_parts.append(str(chunk[0] or ""))

    translated = "".join(translated_parts).strip()
    return translated or source_text


def _translate_tracking_share_text(text: str, target_lang: str) -> str:
    source_text = str(text or "").strip()
    if not source_text or target_lang == "da" or not _should_translate_tracking_share_text(source_text):
        return source_text

    key = (target_lang, source_text)
    with TRACKING_SHARE_TRANSLATE_CACHE_LOCK:
        cached = TRACKING_SHARE_TRANSLATE_CACHE.get(key)
    if isinstance(cached, str) and cached.strip():
        return cached

    translated = _translate_tracking_share_text_via_google(source_text, target_lang)
    translated_clean = str(translated or source_text).strip() or source_text

    with TRACKING_SHARE_TRANSLATE_CACHE_LOCK:
        if len(TRACKING_SHARE_TRANSLATE_CACHE) >= TRACKING_SHARE_TRANSLATE_CACHE_MAX_ITEMS:
            try:
                TRACKING_SHARE_TRANSLATE_CACHE.clear()
            except Exception:
                pass
        TRACKING_SHARE_TRANSLATE_CACHE[key] = translated_clean

    return translated_clean


def _translate_tracking_share_texts(texts: list[str], target_lang: str) -> list[str]:
    if target_lang == "da":
        return [str(text or "").strip() for text in texts]
    return [_translate_tracking_share_text(text, target_lang) for text in texts]


def _tracking_candidates_from_text(raw_text: Any) -> list[str]:
    text = str(raw_text or "")
    if not text:
        return []

    text = text.replace("\u00a0", " ").replace("\u202f", " ").replace("\u2007", " ")
    out: list[str] = []
    seen: set[str] = set()

    def push_candidate(value: Any) -> None:
        raw = str(value or "").strip()
        if not raw:
            return
        try:
            normalized = normalize_tracking_number(raw)
        except Exception:
            return
        key = normalized.lower()
        if key in seen:
            return
        seen.add(key)
        out.append(normalized)

    for match in TRACKING_LABEL_GS1_RE.finditer(text):
        digits = re.sub(r"\D", "", str(match.group(1) or ""))
        if 16 <= len(digits) <= 24:
            push_candidate(digits)

    for match in TRACKING_LABEL_DIGIT_BLOCK_RE.finditer(text):
        digits = re.sub(r"\D", "", str(match.group(0) or ""))
        if 16 <= len(digits) <= 24:
            push_candidate(digits)

    return out


def _extract_tracking_number_from_label_pdf(pdf_bytes: bytes) -> str:
    if PdfReader is None:
        raise RuntimeError("PDF-udtræk er ikke tilgængeligt på serveren")

    if not pdf_bytes:
        raise ValueError("PDF-filen er tom")

    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
    except Exception as exc:
        raise ValueError("Kunne ikke læse PDF-filen") from exc

    total_pages = len(reader.pages)
    if total_pages <= 0:
        raise ValueError("PDF-filen indeholder ingen sider")

    text_chunks: list[str] = []
    page_limit = min(total_pages, TRACKING_LABEL_PDF_MAX_PAGES)
    for idx in range(page_limit):
        try:
            page_text = str(reader.pages[idx].extract_text() or "")
        except Exception:
            page_text = ""
        if page_text.strip():
            text_chunks.append(page_text)

    if not text_chunks:
        raise ValueError("PDF-filen indeholder ikke læsbar tekst (forsøg en tekst-baseret label-PDF)")

    combined = "\n".join(text_chunks)
    candidates = _tracking_candidates_from_text(combined)
    if not candidates:
        raise ValueError("Kunne ikke finde et gyldigt pakkenummer i label-PDF")
    return candidates[0]


def build_tracking_share_url(token: str) -> str:
    base = str(get_setting("external_base_url", "") or "").strip().rstrip("/")
    if not base:
        base = request.host_url.rstrip("/")
    return f"{base}/tracking/{str(token or '').strip()}"


def _tracking_share_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    item = _tracking_row_to_dict(row)
    item["share_id"] = int(row["share_id"] or 0)
    item["share_created_at"] = str(row["share_created_at"] or "")
    item["share_last_used_at"] = str(row["share_last_used_at"] or "")
    return item


def _resolve_tracking_share(token: str) -> Optional[sqlite3.Row]:
    digest = token_digest(token)
    with closing(get_conn()) as conn:
        row = conn.execute(
            """
            SELECT
                l.id AS share_id,
                l.created_at AS share_created_at,
                l.last_used_at AS share_last_used_at,
                t.*
            FROM tracking_share_links l
            JOIN tracking_shipments t ON t.id = l.tracking_id
            WHERE l.token_hash=? OR l.token_plain=?
            LIMIT 1
            """,
            (digest, str(token or "")),
        ).fetchone()
    return row


def _touch_tracking_share_used(share_id: int) -> None:
    with closing(get_conn()) as conn:
        conn.execute(
            "UPDATE tracking_share_links SET last_used_at=? WHERE id=?",
            (now_iso(), int(share_id)),
        )
        conn.commit()


def _create_or_get_tracking_share_link(tracking_id: int, actor: str = "") -> tuple[str, str]:
    with closing(get_conn()) as conn:
        shipment = conn.execute(
            "SELECT id FROM tracking_shipments WHERE id=?",
            (int(tracking_id),),
        ).fetchone()
        if shipment is None:
            raise LookupError("Tracking findes ikke")

        existing = conn.execute(
            "SELECT id, token_plain FROM tracking_share_links WHERE tracking_id=?",
            (int(tracking_id),),
        ).fetchone()
        if existing is not None:
            token = str(existing["token_plain"] or "").strip()
            if token:
                return token, build_tracking_share_url(token)

        for _ in range(5):
            token = secrets.token_urlsafe(18)
            try:
                if existing is not None:
                    conn.execute(
                        """
                        UPDATE tracking_share_links
                        SET token_hash=?, token_plain=?, created_by=?, created_at=?
                        WHERE id=?
                        """,
                        (
                            token_digest(token),
                            token,
                            str(actor or ""),
                            now_iso(),
                            int(existing["id"]),
                        ),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO tracking_share_links(
                            tracking_id, token_hash, token_plain, created_by, created_at
                        ) VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            int(tracking_id),
                            token_digest(token),
                            token,
                            str(actor or ""),
                            now_iso(),
                        ),
                    )
                conn.commit()
                return token, build_tracking_share_url(token)
            except sqlite3.IntegrityError:
                continue

    raise RuntimeError("Kunne ikke oprette tracking-link")


def refresh_tracking_shipment(tracking_id: int) -> dict[str, Any]:
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT id, tracking_number FROM tracking_shipments WHERE id=?",
            (int(tracking_id),),
        ).fetchone()
    if row is None:
        raise LookupError("Tracking findes ikke")

    number = str(row["tracking_number"] or "")
    try:
        result = fetch_tracking(number, client_url=get_setting("external_base_url", ""))
    except Exception as exc:
        result = _tracking_error_result(number, exc)

    now = now_iso()
    events_json = json.dumps((result.events or [])[:30], ensure_ascii=False)
    with closing(get_conn()) as conn:
        conn.execute(
            """
            UPDATE tracking_shipments
            SET carrier=?,
                status=?,
                status_code=?,
                summary=?,
                last_event_at=?,
                last_event_text=?,
                last_event_location=?,
                events_json=?,
                tracking_url=?,
                source=?,
                error=?,
                updated_at=?,
                last_checked_at=?
            WHERE id=?
            """,
            (
                str(result.carrier or "bring"),
                str(result.status or ""),
                str(result.status_code or ""),
                str(result.summary or ""),
                str(result.last_event_at or ""),
                str(result.last_event_text or ""),
                str(result.last_event_location or ""),
                events_json,
                str(result.tracking_url or ""),
                str(result.source or ""),
                str(result.error or ""),
                now,
                now,
                int(tracking_id),
            ),
        )
        updated = conn.execute(
            "SELECT * FROM tracking_shipments WHERE id=?",
            (int(tracking_id),),
        ).fetchone()
        conn.commit()

    if updated is None:
        raise LookupError("Tracking findes ikke")
    return _tracking_row_to_dict(updated)


def _normalize_sms_country_code(value: Any, default: str = "+45", strict: bool = False) -> str:
    raw = str(value or "").strip()
    if not raw:
        raw = str(default or "").strip()
    if raw.startswith("+"):
        raw = raw[1:]
    digits = re.sub(r"\D", "", raw)
    if not digits:
        if strict:
            raise ValueError("Vælg et gyldigt land")
        return "+45"
    if len(digits) > 4:
        if strict:
            raise ValueError("Landekode er ugyldig")
        digits = digits[:4]
    return f"+{digits}"


def _normalize_sms_phone_number(value: Any) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _sms_e164(country_code: str, phone_number: str) -> str:
    cc = _normalize_sms_country_code(country_code, default="", strict=False)
    number = _normalize_sms_phone_number(phone_number)
    if not cc or not number:
        return ""
    number_no_leading = number.lstrip("0") or number
    cc_digits = re.sub(r"\D", "", cc)
    if cc_digits and number_no_leading.startswith(cc_digits) and len(number_no_leading) > len(cc_digits):
        return f"+{number_no_leading}"
    return f"{cc}{number_no_leading}"


def _sms_verification_hash(user_id: int, code: str) -> str:
    secret = str(getattr(app, "secret_key", "") or "")
    raw = f"{int(user_id)}:{str(code or '').strip()}:{secret}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _clear_sms_verification_conn(conn: sqlite3.Connection, user_id: int) -> None:
    conn.execute(
        """
        UPDATE users
        SET sms_verification_code_hash='',
            sms_verification_expires_at='',
            sms_verification_country_code='',
            sms_verification_phone_number=''
        WHERE id=?
        """,
        (int(user_id),),
    )


def _load_user_sms_profile(user_id: int) -> dict[str, Any]:
    with closing(get_conn()) as conn:
        row = conn.execute(
            """
            SELECT
                sms_enabled, sms_phone_country_code, sms_phone_number,
                sms_setup_prompted, sms_phone_verified
            FROM users
            WHERE id=?
            """,
            (int(user_id),),
        ).fetchone()

    sms_enabled = bool(int(row["sms_enabled"] or 0)) if row else False
    country_code = _normalize_sms_country_code(
        row["sms_phone_country_code"] if row else "",
        default=DEFAULT_SMS_COUNTRY_CODE,
        strict=False,
    )
    phone_number = _normalize_sms_phone_number(row["sms_phone_number"] if row else "")
    return {
        "sms_enabled": sms_enabled,
        "sms_phone_country_code": country_code,
        "sms_phone_number": phone_number,
        "sms_phone_e164": _sms_e164(country_code, phone_number),
        "sms_setup_prompted": bool(int(row["sms_setup_prompted"] or 0)) if row else False,
        "sms_phone_verified": bool(int(row["sms_phone_verified"] or 0)) if row else False,
    }


def _load_user_onboarding_profile(user_id: int) -> dict[str, bool]:
    with closing(get_conn()) as conn:
        row = conn.execute(
            """
            SELECT
                COALESCE(app_onboarding_seen_v1,0) AS seen,
                COALESCE(app_onboarding_enabled,1) AS enabled
            FROM users
            WHERE id=?
            """,
            (int(user_id),),
        ).fetchone()

    return {
        "app_onboarding_seen_v1": bool(int(row["seen"] if row["seen"] is not None else 0)) if row else False,
        "app_onboarding_enabled": bool(int(row["enabled"] if row["enabled"] is not None else 1)) if row else True,
    }


def _load_user_slice_selection(user_id: int) -> dict[str, Any]:
    default_selection = _default_user_slice_selection()
    try:
        with closing(get_conn()) as conn:
            row = conn.execute(
                "SELECT slice_last_selection_json FROM users WHERE id=?",
                (int(user_id),),
            ).fetchone()
    except sqlite3.OperationalError:
        return default_selection

    raw = str(row["slice_last_selection_json"] or "").strip() if row else ""
    if not raw:
        return default_selection

    try:
        payload = json.loads(raw)
    except Exception:
        return default_selection

    return _normalize_user_slice_selection(payload)


def _save_user_slice_selection(user_id: int, selection: Any) -> dict[str, Any]:
    normalized = _normalize_user_slice_selection(selection)
    payload = json.dumps(
        normalized,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )

    try:
        with closing(get_conn()) as conn:
            conn.execute(
                "UPDATE users SET slice_last_selection_json=? WHERE id=?",
                (payload, int(user_id)),
            )
            conn.commit()
    except sqlite3.OperationalError:
        pass

    return normalized


def _sms_token_fernet() -> Optional[Any]:
    if not SMS_TOKEN_ENCRYPTION_KEY or Fernet is None:
        return None
    try:
        return Fernet(SMS_TOKEN_ENCRYPTION_KEY.encode("utf-8"))
    except Exception:
        return None


def _encrypt_sms_token(token: str) -> str:
    value = str(token or "").strip()
    if not value:
        return ""
    fernet = _sms_token_fernet()
    if fernet is None:
        return value
    try:
        return str(fernet.encrypt(value.encode("utf-8")), "utf-8")
    except Exception:
        return value


def _decrypt_sms_token(token_value: str) -> str:
    value = str(token_value or "").strip()
    if not value:
        return ""
    fernet = _sms_token_fernet()
    if fernet is None:
        return value
    try:
        return str(fernet.decrypt(value.encode("utf-8")), "utf-8")
    except FernetInvalidToken:
        return ""
    except Exception:
        return ""


def _looks_like_fernet_token(token_value: str) -> bool:
    value = str(token_value or "").strip()
    if not value:
        return False
    try:
        padded = value + ("=" * (-len(value) % 4))
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
    except Exception:
        return False
    return bool(decoded) and decoded[0] == 0x80


def _load_sms_gateway_token() -> str:
    enc = str(get_setting(SMS_SETTING_TOKEN_ENC_KEY, "") or "").strip()
    if enc:
        plain = _decrypt_sms_token(enc)
        if plain:
            return plain
        # Older installs could store plaintext in the encrypted setting when
        # SMS_TOKEN_ENCRYPTION_KEY was not configured yet. Migrate that forward
        # once a valid key becomes available, but do not treat real Fernet
        # ciphertext as plaintext if the key was changed.
        if _sms_token_fernet() is not None and not _looks_like_fernet_token(enc):
            encrypted = _encrypt_sms_token(enc)
            if encrypted and encrypted != enc:
                set_setting(SMS_SETTING_TOKEN_ENC_KEY, encrypted)
                set_setting(SMS_SETTING_TOKEN_KEY, "")
            return enc

    legacy_plain = str(get_setting(SMS_SETTING_TOKEN_KEY, "") or "").strip()
    if not legacy_plain:
        return ""

    # Auto-migrate gammel plaintext token til krypteret felt, hvis krypteringsnøgle er sat.
    if _sms_token_fernet() is not None:
        encrypted = _encrypt_sms_token(legacy_plain)
        if encrypted and encrypted != legacy_plain:
            set_setting(SMS_SETTING_TOKEN_ENC_KEY, encrypted)
            set_setting(SMS_SETTING_TOKEN_KEY, "")
    return legacy_plain


def _store_sms_gateway_token(token: str) -> None:
    plain = str(token or "").strip()
    encrypted = _encrypt_sms_token(plain)
    set_setting(SMS_SETTING_TOKEN_ENC_KEY, encrypted)
    # Nulstil legacy plaintext-felt.
    set_setting(SMS_SETTING_TOKEN_KEY, "")


def _sms_token_preview(token: str) -> str:
    value = str(token or "").strip()
    if not value:
        return ""
    return f"{value[:5]}............"


def _load_sms_gateway_settings() -> dict[str, Any]:
    enabled = bool(parse_bool(get_setting(SMS_SETTING_ENABLED_KEY, "0")))
    sender = str(get_setting(SMS_SETTING_SENDER_KEY, "") or "").strip()
    token = _load_sms_gateway_token()
    encryption_active = _sms_token_fernet() is not None
    return {
        "enabled": enabled,
        "sender": sender,
        "token": token,
        "token_configured": bool(token),
        "token_preview": _sms_token_preview(token),
        "encryption_active": encryption_active,
    }


def _makerworld_password_preview(password: str) -> str:
    # Do not expose any part of the credential in UI/API responses.
    return ""


def _makerworld_token_fernet() -> Optional[Any]:
    if not MAKERWORLD_CREDENTIALS_ENCRYPTION_KEY or Fernet is None:
        return None
    try:
        return Fernet(MAKERWORLD_CREDENTIALS_ENCRYPTION_KEY.encode("utf-8"))
    except Exception:
        return None


def _makerworld_legacy_token_fernet() -> Optional[Any]:
    if (
        not SMS_TOKEN_ENCRYPTION_KEY
        or not MAKERWORLD_CREDENTIALS_ENCRYPTION_KEY
        or SMS_TOKEN_ENCRYPTION_KEY == MAKERWORLD_CREDENTIALS_ENCRYPTION_KEY
        or Fernet is None
    ):
        return None
    try:
        return Fernet(SMS_TOKEN_ENCRYPTION_KEY.encode("utf-8"))
    except Exception:
        return None


def _makerworld_encryption_active() -> bool:
    return _makerworld_token_fernet() is not None


def _encrypt_makerworld_password(password: str) -> str:
    value = str(password or "").strip()
    if not value:
        return ""
    fernet = _makerworld_token_fernet()
    if fernet is None:
        return ""
    try:
        return str(fernet.encrypt(value.encode("utf-8")), "utf-8")
    except Exception:
        return ""


def _decrypt_makerworld_password(token_value: str) -> str:
    value = str(token_value or "").strip()
    if not value:
        return ""

    fernet = _makerworld_token_fernet()
    if fernet is None:
        return ""

    try:
        return str(fernet.decrypt(value.encode("utf-8")), "utf-8")
    except FernetInvalidToken:
        # Backward compatibility: migrate credentials previously encrypted
        # with SMS_TOKEN_ENCRYPTION_KEY to the dedicated MakerWorld key.
        legacy = _makerworld_legacy_token_fernet()
        if legacy is None:
            return ""
        try:
            plain = str(legacy.decrypt(value.encode("utf-8")), "utf-8")
        except Exception:
            return ""
        migrated = _encrypt_makerworld_password(plain)
        if migrated and migrated != value:
            set_setting(MAKERWORLD_SETTING_PASSWORD_ENC_KEY, migrated)
            set_setting(MAKERWORLD_SETTING_PASSWORD_KEY, "")
        return plain
    except Exception:
        return ""


def _load_makerworld_password() -> str:
    enc = str(get_setting(MAKERWORLD_SETTING_PASSWORD_ENC_KEY, "") or "").strip()
    if enc:
        plain = _decrypt_makerworld_password(enc)
        if plain:
            return plain
        # Older installs could store plaintext in the encrypted setting when
        # encryption was not configured yet. Migrate that forward
        # once a valid key becomes available, but do not treat real Fernet
        # ciphertext as plaintext if the key was changed.
        if _makerworld_encryption_active() and not _looks_like_fernet_token(enc):
            encrypted = _encrypt_makerworld_password(enc)
            if encrypted and encrypted != enc:
                set_setting(MAKERWORLD_SETTING_PASSWORD_ENC_KEY, encrypted)
                set_setting(MAKERWORLD_SETTING_PASSWORD_KEY, "")
            return enc

    legacy_plain = str(get_setting(MAKERWORLD_SETTING_PASSWORD_KEY, "") or "").strip()
    if not legacy_plain:
        return ""

    if not _makerworld_encryption_active():
        return ""

    # Auto-migrate gammel plaintext kodeord til krypteret felt, hvis krypteringsnøgle er sat.
    encrypted = _encrypt_makerworld_password(legacy_plain)
    if encrypted and encrypted != legacy_plain:
        set_setting(MAKERWORLD_SETTING_PASSWORD_ENC_KEY, encrypted)
        set_setting(MAKERWORLD_SETTING_PASSWORD_KEY, "")
    return legacy_plain


def _store_makerworld_password(password: str) -> None:
    plain = str(password or "").strip()
    if not plain:
        set_setting(MAKERWORLD_SETTING_PASSWORD_ENC_KEY, "")
        set_setting(MAKERWORLD_SETTING_PASSWORD_KEY, "")
        return

    if not _makerworld_encryption_active():
        raise ValueError("MAKERWORLD_CREDENTIALS_ENCRYPTION_KEY mangler")

    encrypted = _encrypt_makerworld_password(plain)
    if not encrypted or encrypted == plain:
        raise ValueError("Kunne ikke kryptere MakerWorld kodeord med MAKERWORLD_CREDENTIALS_ENCRYPTION_KEY")

    set_setting(MAKERWORLD_SETTING_PASSWORD_ENC_KEY, encrypted)
    # Nulstil legacy plaintext-felt.
    set_setting(MAKERWORLD_SETTING_PASSWORD_KEY, "")


def _load_makerworld_settings() -> dict[str, Any]:
    username = str(get_setting(MAKERWORLD_SETTING_USERNAME_KEY, "") or "").strip()
    password = _load_makerworld_password()
    encryption_active = _makerworld_encryption_active()
    return {
        "username": username,
        "password": password,
        "password_configured": bool(password),
        "password_preview": _makerworld_password_preview(password),
        "encryption_active": encryption_active,
    }


def _sms_gateway_msisdn(phone_e164: str) -> str:
    return re.sub(r"\D", "", str(phone_e164 or ""))


def _send_gateway_sms(
    *,
    message: str,
    recipient_e164: str,
    token_override: str = "",
    sender_override: str = "",
    ignore_enabled: bool = False,
) -> tuple[bool, str]:
    settings_data = _load_sms_gateway_settings()
    if not ignore_enabled and not bool(settings_data.get("enabled")):
        return False, "SMS gateway er slået fra i indstillinger"

    token = str(token_override or settings_data.get("token") or "").strip()
    sender = str(sender_override or settings_data.get("sender") or "").strip()
    if not token:
        return False, "SMS token mangler"
    if not sender:
        return False, "SMS afsender mangler"

    text = str(message or "").strip()
    if not text:
        return False, "SMS besked mangler"

    msisdn = _sms_gateway_msisdn(recipient_e164)
    if len(msisdn) < 4:
        return False, "Ugyldigt modtagernummer"

    body = {
        "sender": sender,
        "message": text,
        "recipients": [{"msisdn": int(msisdn)}],
    }
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    try:
        auth_raw = f"{token}:".encode("ascii")
    except UnicodeEncodeError:
        return False, "SMS token indeholder ugyldige tegn"
    auth = base64.b64encode(auth_raw).decode("ascii")

    req = urllib_request.Request(
        SMS_GATEWAY_URL,
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Basic {auth}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )

    try:
        with urllib_request.urlopen(req, timeout=20) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            if status >= 300:
                return False, f"GatewayAPI svarede med HTTP {status}"
            return True, ""
    except urllib_error.HTTPError as exc:
        try:
            raw = exc.read().decode("utf-8", errors="ignore")
        except Exception:
            raw = ""
        msg = raw.strip()
        if len(msg) > 240:
            msg = msg[:240]
        return False, msg or f"GatewayAPI fejl HTTP {int(exc.code or 0)}"
    except Exception as exc:
        return False, str(exc)[:240] or "Uventet SMS fejl"


def _sms_text_project_ready(owner_name: str) -> str:
    name = str(owner_name or "").strip() or "kunde"
    return (
        f"Hej {name}\n\n"
        "Dit projekt er nu færdigprintet. Pakken med dine ting, vil nu blive pakket, og sendes snarest.\n\n"
        "Med venlig hilsen\n"
        "Christian Glerup"
    )


def _project_sms_state(project_row: sqlite3.Row) -> dict[str, Any]:
    owner_user_id = int(project_row["owner_user_id"] or 0)
    owner_username = str(project_row["owner_username"] or "").strip()
    gateway = _load_sms_gateway_settings()

    with closing(get_conn()) as conn:
        row = conn.execute(
            """
            SELECT username, sms_enabled, sms_phone_country_code, sms_phone_number
            FROM users
            WHERE id=?
            """,
            (owner_user_id,),
        ).fetchone()

    profile = _load_user_sms_profile(owner_user_id) if row is not None else {}
    sms_enabled_user = bool(parse_bool(row["sms_enabled"])) if row is not None else False
    recipient_e164 = str(profile.get("sms_phone_e164") or "")
    available = (
        bool(gateway.get("enabled"))
        and bool(str(gateway.get("sender") or "").strip())
        and bool(str(gateway.get("token") or "").strip())
        and sms_enabled_user
        and bool(recipient_e164)
    )

    return {
        "available": available,
        "owner_user_id": owner_user_id,
        "owner_username": owner_username or str((row["username"] if row is not None else "") or ""),
        "recipient_e164": recipient_e164,
        "sms_phone_verified": bool(profile.get("sms_phone_verified")),
    }


def _normalize_positive_ids(values: Any) -> list[int]:
    if not isinstance(values, list):
        return []
    out: list[int] = []
    seen: set[int] = set()
    for value in values:
        try:
            item_id = int(value)
        except Exception:
            continue
        if item_id <= 0 or item_id in seen:
            continue
        seen.add(item_id)
        out.append(item_id)
    return out


def _share_row_file_ids(share_row: sqlite3.Row) -> list[int]:
    raw = str(share_row["file_ids_json"] or "").strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except Exception:
        return []
    return _normalize_positive_ids(parsed)


def _create_project_printed_share(
    *,
    project_row: sqlite3.Row,
    file_ids: list[int],
    actor_user_id: int,
) -> str:
    ids = _normalize_positive_ids(file_ids)
    if not ids:
        raise ValueError("Ingen filer at dele")

    placeholders = ",".join("?" for _ in ids)
    with closing(get_conn()) as conn:
        file_rows = conn.execute(
            f"SELECT id, folder_path FROM files WHERE id IN ({placeholders}) ORDER BY id",
            tuple(ids),
        ).fetchall()
        found_ids = {int(r["id"]) for r in file_rows}
        missing = [fid for fid in ids if fid not in found_ids]
        if missing:
            raise ValueError("En eller flere filer findes ikke")

        folder_paths: list[str] = []
        for row in file_rows:
            folder = normalize_folder_path(str(row["folder_path"] or ""))
            if folder and folder not in folder_paths:
                folder_paths.append(folder)
        if not folder_paths:
            raise ValueError("Kunne ikke finde mapper for projektfiler")

        token_plain = secrets.token_urlsafe(18)
        token_hash = token_digest(token_plain)
        title = str(project_row["title"] or "").strip() or f"Projekt {int(project_row['id'] or 0)}"
        share_name = f"Printet: {title}"[:120]
        external_base = str(get_setting("external_base_url", "") or "").strip()
        use_external = 1 if external_base else 0
        expires_at = (datetime.now(timezone.utc) + timedelta(days=30)).replace(microsecond=0).isoformat().replace("+00:00", "Z")

        cur = conn.execute(
            """
            INSERT INTO share_links(
                token_hash, token_plain, share_name, folder_path,
                permission, expires_at, revoked, use_external_base_url,
                project_id, file_ids_json, printed_only,
                password_hash, require_visitor_name, created_by_user_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                token_hash,
                token_plain,
                share_name,
                folder_paths[0],
                "view",
                expires_at,
                use_external,
                int(project_row["id"] or 0),
                json.dumps(ids, ensure_ascii=False),
                1,
                None,
                0,
                int(actor_user_id),
                now_iso(),
            ),
        )
        share_id = int(cur.lastrowid)
        for folder in folder_paths:
            conn.execute(
                "INSERT OR IGNORE INTO share_link_folders(share_id, folder_path, created_at) VALUES(?,?,?)",
                (share_id, folder, now_iso()),
            )
        conn.commit()

    return build_share_url(token_plain, bool(use_external))


def _send_project_printed_sms(
    *,
    project_row: sqlite3.Row,
    printed_file_ids: list[int],
    actor_username: str,
    actor_user_id: int,
) -> tuple[bool, str]:
    sms_state = _project_sms_state(project_row)
    if not bool(sms_state.get("available")):
        return False, "SMS er ikke aktiveret for denne bruger/profil"

    sms_text = _sms_text_project_ready(str(sms_state.get("owner_username") or ""))
    ok, error_text = _send_gateway_sms(
        message=sms_text,
        recipient_e164=str(sms_state.get("recipient_e164") or ""),
    )
    if ok:
        log_activity(
            kind="sms",
            action="send",
            message=f"SMS sendt for projekt {int(project_row['id'] or 0)}",
            level="info",
            folder_path=str(project_row["owner_home_folder"] or ""),
            target=str(project_row["title"] or f"Projekt #{int(project_row['id'] or 0)}"),
            actor=str(actor_username or ""),
        )
        return True, ""

    log_activity(
        kind="sms",
        action="error",
        message=f"SMS fejl for projekt {int(project_row['id'] or 0)}: {error_text}",
        level="error",
        folder_path=str(project_row["owner_home_folder"] or ""),
        target=str(project_row["title"] or f"Projekt #{int(project_row['id'] or 0)}"),
        actor=str(actor_username or ""),
    )
    return False, error_text or "Ukendt SMS fejl"


def migrate_thumbnail_render_style_if_needed() -> None:
    current = str(get_setting("thumb_render_style_version", "") or "").strip()
    if current == THUMB_RENDER_STYLE_VERSION:
        return
    if current in {"9", "10"}:
        # Keep serving existing images. Version 10 already rendered the meshes,
        # but an empty first plate could leave a completely transparent fallback.
        with closing(get_conn()) as conn:
            rows = conn.execute("""SELECT id, thumb_rel FROM files
                                   WHERE lower(ext)='.3mf' AND thumb_status='ready'""").fetchall()
            rebuild = []
            for row in rows:
                if current == "10" and Image is not None:
                    try:
                        with Image.open(_thumbnail_abs_path_from_rel(row["thumb_rel"])) as image:
                            if image.getbbox():
                                continue
                    except (OSError, ValueError, Image.DecompressionBombError):
                        pass
                rebuild.append((row["id"],))
            conn.executemany("UPDATE files SET thumb_status='queued' WHERE id=? AND thumb_status='ready'", rebuild)
            conn.commit()
        set_setting("thumb_render_style_version", THUMB_RENDER_STYLE_VERSION)
        return

    rels_to_remove: list[str] = []
    with closing(get_conn()) as conn:
        rows = conn.execute(
            f"""
            SELECT id, thumb_rel
            FROM files
            WHERE lower(COALESCE(ext,'')) IN ({",".join("?" for _ in THUMBABLE_3D_EXTENSIONS)})
            """,
            tuple(sorted(THUMBABLE_3D_EXTENSIONS)),
        ).fetchall()

        for row in rows:
            rel = str(row["thumb_rel"] or "").strip()
            if rel:
                rels_to_remove.append(rel)

        conn.execute(
            f"""
            UPDATE files
            SET thumb_rel='',
                thumb_status='queued',
                thumb_error='',
                thumb_updated_at=?
            WHERE lower(COALESCE(ext,'')) IN ({",".join("?" for _ in THUMBABLE_3D_EXTENSIONS)})
            """,
            (now_iso(), *tuple(sorted(THUMBABLE_3D_EXTENSIONS))),
        )
        conn.commit()

    for rel in rels_to_remove:
        _safe_remove_thumbnail(rel)

    set_setting("thumb_render_style_version", THUMB_RENDER_STYLE_VERSION)


def _clean_folder_kind(value: str) -> str:
    kind = str(value or "").strip().lower()
    if kind not in {FOLDER_KIND_USER, FOLDER_KIND_APP_DAILY}:
        kind = FOLDER_KIND_USER
    return kind


def ensure_folder_record(
    folder_path: str,
    owner_user_id: Optional[int] = None,
    folder_kind: str = FOLDER_KIND_USER,
) -> None:
    folder = normalize_folder_path(folder_path)
    if not folder:
        return
    clean_kind = _clean_folder_kind(folder_kind)
    with closing(get_conn()) as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO folders(folder_path, owner_user_id, folder_kind, created_at)
            VALUES(?,?,?,?)
            """,
            (folder, int(owner_user_id) if owner_user_id else None, clean_kind, now_iso()),
        )
        conn.commit()


def ensure_upload_folder_hierarchy(
    folder_path: str,
    owner_user_id: Optional[int] = None,
    folder_kind: str = FOLDER_KIND_USER,
) -> str:
    folder = normalize_folder_path(folder_path)
    if not folder:
        return ""
    _, abs_folder = folder_abs_path(folder)
    abs_folder.mkdir(parents=True, exist_ok=True)
    parts = folder.split("/")
    start_len = 2 if len(parts) >= 2 and parts[0].lower() == "users" else 1
    folder_items = ["/".join(parts[:idx]) for idx in range(start_len, len(parts) + 1)]
    for item in folder_items:
        ensure_folder_record(item, owner_user_id=owner_user_id, folder_kind=folder_kind)
    return folder


def ensure_user_home_folder(user_id: int, username: str, home_folder: str) -> None:
    _ = username
    folder, abs_folder = folder_abs_path(home_folder)
    abs_folder.mkdir(parents=True, exist_ok=True)

    with closing(get_conn()) as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO folders(folder_path, owner_user_id, folder_kind, created_at)
            VALUES(?,?,?,?)
            """,
            (folder, int(user_id), FOLDER_KIND_USER, now_iso()),
        )
        conn.execute(
            "INSERT OR REPLACE INTO user_folder_access(user_id, folder_path, permission, created_at) VALUES(?,?,?,?)",
            (int(user_id), folder, "manage", now_iso()),
        )
        conn.commit()


def ensure_user_storage_ready(user: User) -> str:
    home_folder = normalize_folder_path(str(user.home_folder or ""))
    if not home_folder:
        fallback = normalize_folder_path(f"users/{username_to_folder_slug(user.username, int(user.id))}")
        if fallback:
            home_folder = fallback
            try:
                with closing(get_conn()) as conn:
                    conn.execute("UPDATE users SET home_folder=? WHERE id=?", (home_folder, int(user.id)))
                    conn.commit()
            except Exception:
                pass
            user.home_folder = home_folder

    if not home_folder:
        raise ValueError("Kunne ikke bestemme brugerens hjemmemappe")

    ensure_user_home_folder(int(user.id), str(user.username), home_folder)
    return home_folder


def _today_folder_segment() -> str:
    return now_local().strftime("%d-%m-%Y")


def _is_direct_child_folder(parent: str, child: str) -> bool:
    parent_norm = normalize_folder_path(parent)
    child_norm = normalize_folder_path(child)
    if not parent_norm or not child_norm.startswith(parent_norm + "/"):
        return False
    remainder = child_norm[len(parent_norm) + 1 :]
    return bool(remainder) and "/" not in remainder


def _folder_kind_for_path(folder_path: str) -> str:
    folder = normalize_folder_path(folder_path)
    if not folder:
        return FOLDER_KIND_USER
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT folder_kind FROM folders WHERE folder_path=?",
            (folder,),
        ).fetchone()
    return _clean_folder_kind(str(row["folder_kind"] or "")) if row else FOLDER_KIND_USER


def ensure_user_daily_upload_folder(user: User) -> str:
    home_folder = ensure_user_storage_ready(user)
    day_segment = _today_folder_segment()
    day_folder = normalize_folder_path(f"{home_folder}/{day_segment}")
    _, abs_day_folder = folder_abs_path(day_folder)
    abs_day_folder.mkdir(parents=True, exist_ok=True)
    with closing(get_conn()) as conn:
        existing = conn.execute(
            "SELECT folder_kind FROM folders WHERE folder_path=?",
            (day_folder,),
        ).fetchone()
        if existing is None:
            conn.execute(
                """
                INSERT INTO folders(folder_path, owner_user_id, folder_kind, created_at)
                VALUES(?,?,?,?)
                """,
                (day_folder, int(user.id), FOLDER_KIND_APP_DAILY, now_iso()),
            )
        elif _clean_folder_kind(str(existing["folder_kind"] or "")) == FOLDER_KIND_APP_DAILY:
            conn.execute(
                "UPDATE folders SET owner_user_id=COALESCE(owner_user_id, ?) WHERE folder_path=?",
                (int(user.id), day_folder),
            )
        conn.commit()
    return day_folder


def _folder_tree_has_file_rows(conn: sqlite3.Connection, folder_path: str) -> bool:
    row = conn.execute(
        """
        SELECT 1
        FROM files
        WHERE folder_path=? OR folder_path LIKE ?
        LIMIT 1
        """,
        (folder_path, f"{folder_path}/%"),
    ).fetchone()
    return row is not None


def _folder_tree_has_child_folder_rows(conn: sqlite3.Connection, folder_path: str) -> bool:
    row = conn.execute(
        """
        SELECT 1
        FROM folders
        WHERE folder_path LIKE ?
        LIMIT 1
        """,
        (f"{folder_path}/%",),
    ).fetchone()
    return row is not None


def _folder_abs_is_empty(folder_path: str) -> bool:
    _, abs_folder = folder_abs_path(folder_path)
    if not abs_folder.exists():
        return True
    if not abs_folder.is_dir():
        return False
    try:
        next(abs_folder.iterdir())
        return False
    except StopIteration:
        return True


def cleanup_empty_user_daily_folders(user: User) -> int:
    home_folder = ensure_user_storage_ready(user)
    today_segment = _today_folder_segment()
    removed = 0
    with closing(get_conn()) as conn:
        rows = conn.execute(
            """
            SELECT folder_path
            FROM folders
            WHERE owner_user_id=? AND folder_kind=?
            ORDER BY LENGTH(folder_path) DESC
            """,
            (int(user.id), FOLDER_KIND_APP_DAILY),
        ).fetchall()
        for row in rows:
            folder = normalize_folder_path(str(row["folder_path"] or ""))
            if not _is_direct_child_folder(home_folder, folder):
                continue
            segment = folder.rsplit("/", 1)[-1]
            if segment == today_segment or not DATE_FOLDER_RE.match(segment):
                continue
            if _folder_tree_has_child_folder_rows(conn, folder):
                continue
            if _folder_tree_has_file_rows(conn, folder):
                continue
            if not _folder_abs_is_empty(folder):
                continue

            _, abs_folder = folder_abs_path(folder)
            try:
                if abs_folder.exists():
                    abs_folder.rmdir()
            except Exception:
                continue
            conn.execute("DELETE FROM folders WHERE folder_path=?", (folder,))
            removed += 1
        conn.commit()

    if removed:
        log_activity(
            kind="folder",
            action="cleanup",
            message=f"Fjernede {removed} tomme app-oprettede datomapper.",
            level="info",
            folder_path=home_folder,
            target=f"{removed} datomapper",
            actor=str(user.username or ""),
        )
    return removed


def prepare_user_daily_folders(user: User) -> str:
    ensure_user_storage_ready(user)
    cleanup_empty_user_daily_folders(user)
    return ensure_user_daily_upload_folder(user)


def user_daily_folder_allows_writes(user: User, folder_path: str) -> bool:
    home_folder = ensure_user_storage_ready(user)
    folder = normalize_folder_path(str(folder_path or ""))
    if not home_folder or folder == home_folder:
        return False
    if not folder.startswith(home_folder + "/"):
        return False

    relative = folder[len(home_folder) + 1 :]
    day_segment = relative.split("/", 1)[0] if relative else ""
    if not DATE_FOLDER_RE.match(day_segment):
        return False

    day_folder = normalize_folder_path(f"{home_folder}/{day_segment}")
    with closing(get_conn()) as conn:
        row = conn.execute(
            """
            SELECT 1
            FROM folders
            WHERE folder_path=?
              AND (owner_user_id=? OR owner_user_id IS NULL)
            LIMIT 1
            """,
            (day_folder, int(user.id)),
        ).fetchone()
    return row is not None


def resolve_user_upload_folder(user: User, requested_folder: str, base_folder: str = "") -> str:
    _ = base_folder
    home_folder = ensure_user_storage_ready(user)
    requested = normalize_folder_path(str(requested_folder or ""))
    if not requested or requested == home_folder:
        raise ValueError("Upload kan kun ske inde i en datomappe.")
    if not user_daily_folder_allows_writes(user, requested):
        raise ValueError("Upload kan kun ske inde i en datomappe.")
    return requested


def _home_folder_is_in_use(conn: sqlite3.Connection, home_folder: str) -> bool:
    folder = normalize_folder_path(home_folder)
    if not folder:
        return True

    in_users = conn.execute(
        "SELECT 1 FROM users WHERE home_folder=? LIMIT 1",
        (folder,),
    ).fetchone()
    if in_users is not None:
        return True

    in_folders = conn.execute(
        """
        SELECT 1
        FROM folders
        WHERE folder_path=? OR folder_path LIKE ?
        LIMIT 1
        """,
        (folder, f"{folder}/%"),
    ).fetchone()
    if in_folders is not None:
        return True

    in_files = conn.execute(
        """
        SELECT 1
        FROM files
        WHERE folder_path=? OR folder_path LIKE ?
        LIMIT 1
        """,
        (folder, f"{folder}/%"),
    ).fetchone()
    if in_files is not None:
        return True

    try:
        _, abs_folder = folder_abs_path(folder)
        if abs_folder.exists():
            return True
    except Exception:
        # Keep safe on path resolution errors and avoid assigning this folder.
        return True

    return False


def create_user_with_password_hash(
    username: str,
    password_hash: str,
    role: str = "user",
    first_name: str = "",
    last_initial: str = "",
    language: str = DEFAULT_USER_LANGUAGE,
    require_name: bool = False,
) -> int:
    clean_username = normalize_username(username)
    clean_first_name = normalize_person_name(first_name, "Navn", required=require_name, forbid_email=True)
    clean_last_initial = normalize_last_initial(last_initial, required=require_name)
    pwd_hash = str(password_hash or "").strip()
    if not pwd_hash:
        raise ValueError("Password mangler.")

    role_norm = "admin" if str(role or "").strip().lower() == "admin" else "user"
    lang = normalize_user_language(language)

    with closing(get_conn()) as conn:
        base_segment = user_profile_folder_segment(clean_username, clean_first_name, clean_last_initial)
        home_folder = normalize_folder_path(f"users/{base_segment}")
        suffix = 1
        while _home_folder_is_in_use(conn, home_folder):
            suffix += 1
            home_folder = normalize_folder_path(f"users/{base_segment}-{suffix}")

        cur = conn.execute(
            "INSERT INTO users(username, first_name, last_initial, language, password_hash, role, home_folder, created_at) VALUES(?,?,?,?,?,?,?,?)",
            (clean_username, clean_first_name, clean_last_initial, lang, pwd_hash, role_norm, home_folder, now_iso()),
        )
        conn.commit()
        user_id = int(cur.lastrowid)

    ensure_user_home_folder(user_id, clean_username, home_folder)
    return user_id


def create_user(
    username: str,
    password: str,
    role: str = "user",
    first_name: str = "",
    last_name: str = "",
    language: str = DEFAULT_USER_LANGUAGE,
    require_name: bool = False,
) -> int:
    clean_last_initial = last_name_to_initial(last_name, required=require_name, forbid_email=True)
    if len(str(password or "")) < 4:
        raise ValueError("Password skal være mindst 4 tegn.")
    return create_user_with_password_hash(
        username,
        generate_password_hash(password),
        role=role,
        first_name=first_name,
        last_initial=clean_last_initial,
        language=language,
        require_name=require_name,
    )


def fetch_user_by_username(username: str) -> Optional[User]:
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT id, username, first_name, last_initial, language, role, home_folder FROM users WHERE username=?",
            (str(username or "").strip(),),
        ).fetchone()
    return row_to_user(row)


def fetch_user_by_username_casefold(username: str) -> Optional[User]:
    name = str(username or "").strip()
    if not name:
        return None
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT id, username, first_name, last_initial, language, role, home_folder FROM users WHERE lower(username)=lower(?) LIMIT 1",
            (name,),
        ).fetchone()
    return row_to_user(row)


def get_user_by_id(user_id: int) -> Optional[User]:
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT id, username, first_name, last_initial, language, role, home_folder FROM users WHERE id=?",
            (int(user_id),),
        ).fetchone()
    return row_to_user(row)


def user_acl_rows(user_id: int) -> list[sqlite3.Row]:
    with closing(get_conn()) as conn:
        return conn.execute(
            "SELECT folder_path, permission FROM user_folder_access WHERE user_id=?",
            (int(user_id),),
        ).fetchall()


def permission_for_user_folder(user: User, folder_path: str) -> str:
    if user.is_admin:
        return "manage"

    normalized = normalize_folder_path(folder_path)

    if not normalized:
        return "view"

    best = 0
    rows = user_acl_rows(user.id)
    for row in rows:
        acl_folder = normalize_folder_path(str(row["folder_path"] or ""))
        if not acl_folder:
            continue
        if normalized == acl_folder or normalized.startswith(acl_folder + "/"):
            perm = str(row["permission"] or "view")
            best = max(best, PERMISSION_RANK.get(perm, 0))

    return RANK_PERMISSION.get(best, "")


def user_can_access_file(user: User, file_row: sqlite3.Row, needed: str = "view") -> bool:
    folder = normalize_folder_path(str(file_row["folder_path"] or ""))
    if _is_print_ready_project_files_folder_path(folder):
        return False
    return permission_allows(permission_for_user_folder(user, folder), needed)


def list_accessible_folders(user: User) -> list[dict]:
    candidates: set[str] = set()
    if user.is_admin:
        with closing(get_conn()) as conn:
            rows = conn.execute(
                "SELECT folder_path FROM folders UNION SELECT folder_path FROM files"
            ).fetchall()
        for row in rows:
            path = normalize_folder_path(str(row["folder_path"] or ""))
            if path and not _is_print_ready_project_files_folder_path(path):
                candidates.add(path)
    else:
        rows = user_acl_rows(user.id)
        for row in rows:
            path = normalize_folder_path(str(row["folder_path"] or ""))
            if path and not _is_print_ready_project_files_folder_path(path):
                candidates.add(path)

        with closing(get_conn()) as conn:
            folder_rows = conn.execute(
                "SELECT folder_path FROM folders UNION SELECT folder_path FROM files"
            ).fetchall()

        for row in folder_rows:
            path = normalize_folder_path(str(row["folder_path"] or ""))
            if not path or _is_print_ready_project_files_folder_path(path):
                continue
            if permission_allows(permission_for_user_folder(user, path), "view"):
                candidates.add(path)

    expanded = set(candidates)
    for path in list(candidates):
        expanded.update(_ancestor_paths(path))

    items: list[dict] = []
    for path in sorted(expanded, key=lambda p: p.lower()):
        perm = permission_for_user_folder(user, path)
        if not permission_allows(perm, "view"):
            continue
        folder_kind = _folder_kind_for_path(path)
        items.append(
            {
                "path": path,
                "permission": perm,
                "can_upload": permission_allows(perm, "upload") and folder_allows_upload_target(
                    path,
                    allow_users_subfolders=user.is_admin,
                ),
                "can_manage": permission_allows(perm, "manage"),
                "folder_kind": folder_kind,
                "is_app_daily": folder_kind == FOLDER_KIND_APP_DAILY,
            }
        )

    return items


def _normalize_actor_identity(value: Any) -> str:
    return str(value or "").strip().lower()


def _same_actor_identity(left: Any, right: Any) -> bool:
    a = _normalize_actor_identity(left)
    b = _normalize_actor_identity(right)
    return bool(a) and bool(b) and a == b


def _normalize_unique_positive_ids(values: Iterable[Any]) -> list[int]:
    out: list[int] = []
    seen: set[int] = set()
    for raw in values:
        try:
            value = int(raw)
        except Exception:
            continue
        if value <= 0 or value in seen:
            continue
        seen.add(value)
        out.append(value)
    return out


def _seen_file_ids_for_user(conn: sqlite3.Connection, user_id: int, file_ids: Iterable[Any]) -> set[int]:
    wanted_ids = _normalize_unique_positive_ids(file_ids)
    if not wanted_ids:
        return set()

    out: set[int] = set()
    chunk_size = 800
    for idx in range(0, len(wanted_ids), chunk_size):
        chunk = wanted_ids[idx : idx + chunk_size]
        placeholders = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"SELECT file_id FROM user_file_seen WHERE user_id=? AND file_id IN ({placeholders})",
            (int(user_id), *chunk),
        ).fetchall()
        for row in rows:
            try:
                out.add(int(row["file_id"] or 0))
            except Exception:
                continue
    return out


def _unseen_file_ids_for_rows(conn: sqlite3.Connection, user: User, rows: list[sqlite3.Row]) -> set[int]:
    if not user.is_admin:
        return set()

    actor_name = str(user.username or "")
    candidate_ids: list[int] = []
    for row in rows:
        file_id = int(row["id"] or 0)
        if file_id <= 0:
            continue
        if _same_actor_identity(row["uploaded_by"], actor_name):
            continue
        candidate_ids.append(file_id)

    if not candidate_ids:
        return set()

    seen_ids = _seen_file_ids_for_user(conn, int(user.id), candidate_ids)
    return {file_id for file_id in candidate_ids if file_id not in seen_ids}


def _mark_files_seen_for_user(conn: sqlite3.Connection, user: User, file_ids: Iterable[Any]) -> list[int]:
    wanted_ids = _normalize_unique_positive_ids(file_ids)
    if not wanted_ids:
        return []

    allowed_ids: set[int] = set()
    chunk_size = 800
    for idx in range(0, len(wanted_ids), chunk_size):
        chunk = wanted_ids[idx : idx + chunk_size]
        placeholders = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"SELECT id, folder_path FROM files WHERE id IN ({placeholders})",
            tuple(chunk),
        ).fetchall()
        for row in rows:
            if user_can_access_file(user, row, "view"):
                allowed_ids.add(int(row["id"] or 0))

    if not allowed_ids:
        return []

    already_seen_ids = _seen_file_ids_for_user(conn, int(user.id), allowed_ids)
    newly_seen_ids = set(int(file_id) for file_id in allowed_ids if int(file_id) not in already_seen_ids)

    stamp = now_iso()
    conn.executemany(
        """
        INSERT INTO user_file_seen(user_id, file_id, seen_at)
        VALUES (?, ?, ?)
        ON CONFLICT(user_id, file_id) DO UPDATE SET seen_at=excluded.seen_at
        """,
        [(int(user.id), int(file_id), stamp) for file_id in sorted(allowed_ids)],
    )

    return [file_id for file_id in wanted_ids if file_id in newly_seen_ids]


_UNSEEN_UPLOADS_SQL = """
    FROM files f
    LEFT JOIN user_file_seen s ON s.user_id=:user_id AND s.file_id=f.id
    WHERE s.file_id IS NULL
      AND actor_identity(f.uploaded_by) != :actor
      AND instr('/' || lower(COALESCE(f.folder_path, '')) || '/', :project_folder) = 0
"""


def _unseen_upload_params(user: User) -> dict[str, Any]:
    return {
        "user_id": int(user.id),
        "actor": _normalize_actor_identity(user.username),
        "project_folder": f"/{PRINT_READY_PROJECT_FILES_FOLDER_NAME.lower()}/",
    }


def _unseen_folder_counts_for_user(conn: sqlite3.Connection, user: User) -> dict[str, int]:
    if not user.is_admin:
        return {}

    rows = conn.execute(
        f"SELECT f.folder_path, COUNT(*) AS n {_UNSEEN_UPLOADS_SQL} GROUP BY f.folder_path",
        _unseen_upload_params(user),
    )
    counts: dict[str, int] = {}
    for row in rows:
        folder = normalize_folder_path(row["folder_path"])
        if folder:
            for path in [*_ancestor_paths(folder), folder]:
                counts[path] = counts.get(path, 0) + row["n"]
    return counts


def _unseen_file_rows_for_user(
    conn: sqlite3.Connection,
    user: User,
    limit: int = 12,
    offset: int = 0,
) -> list[sqlite3.Row]:
    if not user.is_admin:
        return []

    try:
        safe_limit = int(limit)
    except Exception:
        safe_limit = 12
    safe_limit = max(1, min(100, safe_limit))
    try:
        safe_offset = int(offset)
    except Exception:
        safe_offset = 0
    safe_offset = max(0, safe_offset)

    rows = conn.execute(
        f"""
        SELECT f.*
        {_UNSEEN_UPLOADS_SQL}
        ORDER BY f.uploaded_at DESC, f.id DESC
        LIMIT :limit OFFSET :offset
        """,
        {**_unseen_upload_params(user), "limit": safe_limit, "offset": safe_offset},
    ).fetchall()

    visible: list[sqlite3.Row] = []
    for row in rows:
        if user_can_access_file(user, row, "view"):
            visible.append(row)
    return visible


def allocate_unique_target(folder_abs: Path, filename: str) -> Path:
    target = folder_abs / filename
    stem = Path(filename).stem
    suffix = Path(filename).suffix
    counter = 1
    while target.exists():
        target = folder_abs / f"{stem}_{counter}{suffix}"
        counter += 1
    return target


def allocate_unique_record_filename(folder_path: str, preferred_filename: str) -> str:
    folder = normalize_folder_path(folder_path)
    _, abs_folder = folder_abs_path(folder)
    preferred = sanitize_filename(preferred_filename)
    stem = str(Path(preferred).stem or "link").strip() or "link"
    suffix = str(Path(preferred).suffix or ".url").strip() or ".url"

    with closing(get_conn()) as conn:
        counter = 0
        while counter < 5000:
            candidate = sanitize_filename(f"{stem}{'' if counter == 0 else f'_{counter}'}{suffix}")
            rel_path = upload_relative_path(folder, candidate)
            row = conn.execute("SELECT 1 FROM files WHERE rel_path=? LIMIT 1", (rel_path,)).fetchone()
            if row is None and not (abs_folder / candidate).exists():
                return candidate
            counter += 1

    return sanitize_filename(f"{stem}-{secrets.token_hex(4)}{suffix}")


def _presupported_sort_match_text(filename: str) -> str:
    stem = str(Path(str(filename or "")).stem or filename or "").lower()
    stem = re.sub(r"[^a-z0-9]+", " ", stem)
    return re.sub(r"\s+", " ", stem).strip()


def filename_suggests_presupported(filename: str) -> bool:
    return bool(PRESUPPORTED_SORT_NAME_RE.search(_presupported_sort_match_text(filename)))


def _allocate_unique_move_filename(
    conn: sqlite3.Connection,
    target_folder: str,
    preferred_filename: str,
    current_file_id: int,
) -> str:
    folder = normalize_folder_path(target_folder)
    _, abs_folder = folder_abs_path(folder)
    preferred = sanitize_filename(preferred_filename)
    stem = str(Path(preferred).stem or "fil").strip() or "fil"
    suffix = str(Path(preferred).suffix or "").strip()

    for counter in range(5000):
        candidate = sanitize_filename(f"{stem}{'' if counter == 0 else f'_{counter}'}{suffix}")
        rel_path = upload_relative_path(folder, candidate)
        row = conn.execute("SELECT id FROM files WHERE rel_path=? LIMIT 1", (rel_path,)).fetchone()
        if row is not None and int(row["id"] or 0) != int(current_file_id):
            continue
        if (abs_folder / candidate).exists():
            continue
        return candidate

    return sanitize_filename(f"{stem}-{secrets.token_hex(4)}{suffix}")


def upsert_file_record(
    folder_path: str,
    filename: str,
    disk_path: Path,
    uploaded_by: str,
    upload_client_id: Optional[str],
    *,
    transaction: Optional[sqlite3.Connection] = None,
) -> sqlite3.Row:
    folder = normalize_folder_path(folder_path)
    rel_path = upload_relative_path(folder, filename)
    ext = Path(filename).suffix.lower()
    mime_type = guess_mime(filename, ext)
    slice_status = "none"
    slice_error = ""
    slice_updated_at = now_iso()
    thumb_status = "queued" if _supports_thumbnail_for_ext(ext) else "none"
    thumb_rel = ""
    thumb_error = ""
    thumb_updated_at = now_iso()

    try:
        file_size = int(disk_path.stat().st_size)
    except Exception:
        file_size = 0

    with (nullcontext(transaction) if transaction is not None else closing(get_conn())) as conn:
        conn.execute(
            """
            INSERT INTO files(
                folder_path, rel_path, filename, ext, mime_type, file_size,
                uploaded_by, uploaded_at, note, quantity,
                slice_status, slice_error, slice_updated_at, upload_client_id,
                thumb_rel, thumb_status, thumb_error, thumb_updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '', 1, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(rel_path) DO UPDATE SET
                filename=excluded.filename,
                ext=excluded.ext,
                mime_type=excluded.mime_type,
                file_size=excluded.file_size,
                uploaded_by=excluded.uploaded_by,
                uploaded_at=excluded.uploaded_at,
                printed=0,
                printed_at=NULL,
                printed_by=NULL,
                slice_status=excluded.slice_status,
                slice_job_id=NULL,
                slice_error=excluded.slice_error,
                slice_updated_at=excluded.slice_updated_at,
                upload_client_id=excluded.upload_client_id,
                thumb_rel=excluded.thumb_rel,
                thumb_status=excluded.thumb_status,
                thumb_error=excluded.thumb_error,
                thumb_updated_at=excluded.thumb_updated_at,
                external_url=NULL,
                external_source=NULL,
                external_title=NULL,
                external_cover_url=NULL,
                external_payload_json=NULL
            """,
            (
                folder,
                rel_path,
                filename,
                ext,
                mime_type,
                file_size,
                str(uploaded_by or ""),
                now_iso(),
                slice_status,
                slice_error,
                slice_updated_at,
                str(upload_client_id or "") if upload_client_id else None,
                thumb_rel,
                thumb_status,
                thumb_error,
                thumb_updated_at,
            ),
        )
        row = conn.execute(
            "SELECT * FROM files WHERE rel_path=?",
            (rel_path,),
        ).fetchone()
        if row is not None:
            conn.execute("DELETE FROM slice_jobs WHERE file_id=?", (row["id"],))
        if transaction is None:
            conn.commit()

    if row is None:
        raise RuntimeError("Kunne ikke oprette filpost")
    return row


def commit_uploaded_file(
    source_path: Path,
    folder_path: str,
    original_name: str,
    uploaded_by: str,
    upload_client_id: Optional[str],
    last_modified_ms: int = 0,
) -> sqlite3.Row:
    folder, abs_folder = folder_abs_path(folder_path)
    abs_folder.mkdir(parents=True, exist_ok=True)
    ensure_folder_record(folder)

    clean_name = sanitize_filename(original_name)
    target = allocate_unique_target(abs_folder, clean_name)

    shutil.move(str(source_path), str(target))
    if last_modified_ms > 0:
        try:
            ts = float(last_modified_ms) / 1000.0
            os.utime(target, (ts, ts))
        except Exception:
            pass

    row = upsert_file_record(
        folder_path=folder,
        filename=target.name,
        disk_path=target,
        uploaded_by=uploaded_by,
        upload_client_id=upload_client_id,
    )
    try:
        log_activity(
            kind="upload",
            action="completed",
            message=f"Fil uploadet ({int(row['file_size'] or 0)} bytes)",
            level="info",
            folder_path=str(row["folder_path"] or folder),
            target=str(row["filename"] or target.name),
            actor=str(uploaded_by or ""),
            file_id=int(row["id"]),
        )
    except Exception:
        pass
    try:
        ext = str(row["ext"] or "").lower()
        if _supports_thumbnail_for_ext(ext):
            enqueue_thumbnail(int(row["id"]))
    except Exception:
        pass
    return row


def _clean_http_url(value: Any) -> str:
    value = str(value or "").strip()
    if not value:
        return ""
    parsed = urllib_parse.urlparse(value)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return ""
    return value


def _external_link_url_from_row(row: sqlite3.Row) -> str:
    return _clean_http_url(_row_value(row, "external_url", ""))


def _print_ready_external_url(row: sqlite3.Row) -> str:
    return _clean_http_url(
        _row_value(row, "current_external_url", "")
        or _row_value(row, "external_url", "")
    )


def _print_ready_external_source(row: sqlite3.Row) -> str:
    value = str(
        _row_value(row, "current_external_source", "")
        or _row_value(row, "external_source", "")
        or ""
    ).strip()
    return value[:120]


def _print_ready_external_title(row: sqlite3.Row) -> str:
    value = str(
        _row_value(row, "current_external_title", "")
        or _row_value(row, "external_title", "")
        or ""
    ).strip()
    return value[:240]


def _print_ready_external_cover_url(row: sqlite3.Row) -> str:
    value = str(
        _row_value(row, "current_external_cover_url", "")
        or _row_value(row, "external_cover_url", "")
        or ""
    ).strip()
    return value[:1000]


def _model_link_url_from_row(row: sqlite3.Row) -> str:
    return _clean_http_url(
        _row_value(row, "current_model_link_url", "")
        or _row_value(row, "model_link_url", "")
    )


def _model_link_source_from_row(row: sqlite3.Row) -> str:
    value = str(
        _row_value(row, "current_model_link_source", "")
        or _row_value(row, "model_link_source", "")
        or ""
    ).strip()
    return value[:120]


def _model_link_title_from_row(row: sqlite3.Row) -> str:
    value = str(
        _row_value(row, "current_model_link_title", "")
        or _row_value(row, "model_link_title", "")
        or ""
    ).strip()
    return value[:240]


def _print_ready_display_name(row: sqlite3.Row) -> str:
    if _print_ready_external_url(row):
        title = _print_ready_external_title(row)
        if title:
            return title
    return str(row["filename"] or "").strip() or "Fil"


def file_disk_path(file_row: sqlite3.Row) -> Path:
    folder, abs_folder = folder_abs_path(str(file_row["folder_path"] or ""))
    _ = folder
    filename = str(file_row["filename"] or "")
    full_path = (abs_folder / filename).resolve()
    if not _is_relative_to(UPLOAD_ROOT, full_path):
        raise ValueError("Ugyldig filsti")
    return full_path


def _delete_file_row_and_disk(file_id: int) -> None:
    file_id_i = int(file_id or 0)
    if file_id_i <= 0:
        return

    with closing(get_conn()) as conn:
        row = conn.execute("SELECT * FROM files WHERE id=?", (file_id_i,)).fetchone()
    if row is None:
        return

    try:
        path = file_disk_path(row)
        if path.exists() and path.is_file():
            path.unlink(missing_ok=True)
    except Exception:
        pass
    _remove_model_preview(file_id_i)
    try:
        _safe_remove_thumbnail(str(row["thumb_rel"] or ""))
    except Exception:
        pass
    try:
        _cleanup_file_attachments_for_file(file_id_i)
    except Exception:
        pass

    with closing(get_conn()) as conn:
        conn.execute("DELETE FROM print_ready_project_assets WHERE file_id=?", (file_id_i,))
        conn.execute("DELETE FROM files WHERE id=?", (file_id_i,))
        conn.commit()


def file_thumb_path(file_row: sqlite3.Row) -> Optional[Path]:
    rel = str(file_row["thumb_rel"] or "").strip()
    if not rel:
        return None
    return _thumbnail_abs_path_from_rel(rel)


def _thumb_cache_token_for_row(row: sqlite3.Row) -> str:
    thumb_rel = str(
        _row_value(row, "thumb_rel", "")
        or _row_value(row, "current_thumb_rel", "")
        or ""
    ).strip()
    thumb_updated_at = str(
        _row_value(row, "thumb_updated_at", "")
        or _row_value(row, "current_thumb_updated_at", "")
        or ""
    ).strip()
    if not thumb_rel and not thumb_updated_at:
        return ""
    digest = hashlib.sha1(f"{thumb_rel}|{thumb_updated_at}".encode("utf-8")).hexdigest()
    return digest[:16]


def _with_cache_version(url: str, token: str) -> str:
    base = str(url or "").strip()
    version = str(token or "").strip()
    if not base or not version:
        return base
    separator = "&" if "?" in base else "?"
    return f"{base}{separator}v={version}"


def _thumb_url_for_row(row: sqlite3.Row, endpoint: str, **params: Any) -> str:
    base_url = url_for(endpoint, **params)
    return _with_cache_version(base_url, _thumb_cache_token_for_row(row))


def _send_thumb_response_cached(thumb_path: Path) -> Any:
    response = send_file(thumb_path, mimetype="image/png", as_attachment=False)
    response.headers["Cache-Control"] = "private, max-age=31536000, immutable"
    return response


def _is_slice_output_ext(ext: str, filename: str = "") -> bool:
    normalized_ext = str(ext or "").strip().lower()
    if normalized_ext == ".gcode":
        return True
    if normalized_ext != ".3mf":
        return False
    return bool(re.search(r"\.gcode(?:_\d+)?\.3mf$", str(filename or "").strip().lower()))


def _expected_slice_output_stem(source_filename: str) -> str:
    source_stem = str(Path(str(source_filename or "")).stem or "").strip()
    if not source_stem:
        return ""
    expected_name = sanitize_filename(f"{source_stem}.gcode")
    return str(Path(expected_name).stem or "").strip().lower()


def _slice_output_name_matches_source(source_filename: str, output_filename: str) -> bool:
    expected_stem = _expected_slice_output_stem(source_filename)
    if not expected_stem:
        return False

    output_name = str(Path(str(output_filename or "")).name or "").strip().lower()
    if re.fullmatch(rf"{re.escape(expected_stem)}(?: \(slice \d+\))?\.gcode(?:_\d+)?\.3mf", output_name):
        return True

    output_stem = str(Path(output_name).stem or "").strip().lower()
    if not output_stem:
        return False

    if output_stem == expected_stem:
        return True

    if output_stem.startswith(f"{expected_stem}_"):
        suffix = output_stem[len(expected_stem) + 1:]
        return suffix.isdigit()

    return False


def _slice_output_rows_for_source_row(source_row: sqlite3.Row, candidate_rows: list[sqlite3.Row]) -> list[sqlite3.Row]:
    source_ext = _effective_file_ext(source_row["ext"], source_row["filename"])
    if not _supports_slicing_for_ext(source_ext):
        return []

    source_filename = str(source_row["filename"] or "")
    source_id = int(source_row["id"] or 0)
    matches: list[sqlite3.Row] = []
    for candidate in candidate_rows:
        candidate_id = int(candidate["id"] or 0)
        if candidate_id and candidate_id == source_id:
            continue

        candidate_ext = str(candidate["ext"] or "").lower()
        candidate_name = str(candidate["filename"] or "")
        if not _is_slice_output_ext(candidate_ext, candidate_name):
            continue

        if _slice_output_name_matches_source(source_filename, candidate_name):
            matches.append(candidate)

    matches.sort(
        key=lambda r: (
            str(r["uploaded_at"] or ""),
            int(r["id"] or 0),
        ),
        reverse=True,
    )
    return matches


def _pick_slice_output_for_source_row(source_row: sqlite3.Row, candidate_rows: list[sqlite3.Row]) -> Optional[sqlite3.Row]:
    matches = _slice_output_rows_for_source_row(source_row, candidate_rows)
    if not matches:
        return None
    return matches[0]


def _pair_visible_file_rows_with_slice_output(rows: list[sqlite3.Row]) -> list[tuple[sqlite3.Row, Optional[sqlite3.Row]]]:
    slice_outputs_by_folder: dict[str, list[sqlite3.Row]] = {}
    visible_rows: list[sqlite3.Row] = []

    for row in rows:
        folder_path = normalize_folder_path(str(row["folder_path"] or ""))
        ext = str(row["ext"] or "").lower()
        if _is_slice_output_ext(ext, str(row["filename"] or "")):
            slice_outputs_by_folder.setdefault(folder_path, []).append(row)
            continue
        visible_rows.append(row)

    paired: list[tuple[sqlite3.Row, Optional[sqlite3.Row]]] = []
    for row in visible_rows:
        folder_path = normalize_folder_path(str(row["folder_path"] or ""))
        output_row = _pick_slice_output_for_source_row(row, slice_outputs_by_folder.get(folder_path, []))
        paired.append((row, output_row))

    return paired


def _parse_first_float_from_text(value: str) -> Optional[float]:
    text = str(value or "")
    match = re.search(r"[-+]?\d+(?:[\.,]\d+)?", text)
    if not match:
        return None

    raw = str(match.group(0) or "").strip().replace(",", ".")
    if not raw:
        return None

    try:
        return float(raw)
    except Exception:
        return None


def _parse_gcode_summary_from_text_lines(lines: Iterable[str]) -> dict[str, Any]:
    print_time_total = ""
    layer_count = 0
    filament_grams: Optional[float] = None
    filament_cost_per_kg: Optional[float] = None
    filament_cost_total: Optional[float] = None

    for line_no, raw_line in enumerate(lines):
        if line_no > 4000:
            break

        line = str(raw_line or "").strip()
        if not line:
            continue

        lowered = line.lower()
        if "executable_block_start" in lowered:
            break

        if not layer_count:
            layer_match = re.match(r"^;\s*total layer number\s*:\s*(\d{1,8})\s*$", lowered)
            if layer_match:
                layer_count = int(layer_match.group(1))

        if not print_time_total:
            model_match = re.search(
                r"^;\s*model printing time\s*:\s*([^;]+?)(?:\s*;\s*total estimated time\s*:\s*([^;]+))?\s*$",
                line,
                flags=re.IGNORECASE,
            )
            if model_match:
                preferred = str(model_match.group(2) or "").strip()
                fallback = str(model_match.group(1) or "").strip()
                print_time_total = preferred or fallback

        if not print_time_total:
            total_time_match = re.search(
                r"^;\s*total estimated time\s*:\s*(.+)$",
                line,
                flags=re.IGNORECASE,
            )
            if total_time_match:
                print_time_total = str(total_time_match.group(1) or "").strip()

        if filament_grams is None:
            grams_match = re.search(
                r"^;\s*total filament weight\s*\[g\]\s*:\s*(.+)$",
                line,
                flags=re.IGNORECASE,
            )
            if grams_match:
                filament_grams = _parse_first_float_from_text(grams_match.group(1))

        if filament_cost_total is None:
            total_cost_match = re.search(
                r"^;\s*total filament cost(?:\s*\[[^\]]+\])?\s*:\s*(.+)$",
                line,
                flags=re.IGNORECASE,
            )
            if total_cost_match:
                filament_cost_total = _parse_first_float_from_text(total_cost_match.group(1))

        if filament_cost_per_kg is None:
            per_kg_match = re.search(
                r"^;\s*filament_cost\s*=\s*(.+)$",
                line,
                flags=re.IGNORECASE,
            )
            if per_kg_match:
                filament_cost_per_kg = _parse_first_float_from_text(per_kg_match.group(1))

        if layer_count and print_time_total and filament_grams is not None and filament_cost_total is not None:
            break

    if filament_cost_total is None and filament_grams is not None and filament_cost_per_kg is not None:
        try:
            filament_cost_total = (float(filament_grams) / 1000.0) * float(filament_cost_per_kg)
        except Exception:
            filament_cost_total = None

    summary: dict[str, Any] = {}
    if layer_count:
        summary["layer_count"] = layer_count
    if print_time_total:
        summary["print_time_total"] = print_time_total
    if filament_grams is not None:
        summary["filament_grams"] = round(float(filament_grams), 3)
    if filament_cost_total is not None:
        summary["filament_cost_kr"] = round(float(filament_cost_total), 2)

    return summary


def _parse_gcode_summary_from_3mf_path(archive_path: Path) -> dict[str, Any]:
    try:
        with zipfile.ZipFile(archive_path, "r") as zf:
            candidates: list[tuple[int, int, str]] = []
            for info in zf.infolist():
                normalized = str(info.filename or "").replace("\\", "/").strip().lstrip("/")
                lowered = normalized.lower()
                if not lowered or lowered.endswith("/"):
                    continue
                if not lowered.endswith(".gcode"):
                    continue

                priority = 4
                if lowered == "metadata/plate_1.gcode":
                    priority = 0
                elif re.fullmatch(r"metadata/plate_\d+\.gcode", lowered):
                    priority = 1
                elif lowered.startswith("metadata/"):
                    priority = 2
                elif lowered.endswith("/plate_1.gcode"):
                    priority = 1

                candidates.append((priority, len(lowered), normalized))

            if not candidates:
                return {}

            candidates.sort(key=lambda item: (item[0], item[1], item[2]))
            selected_name = str(candidates[0][2] or "")
            if not selected_name:
                return {}

            with zf.open(selected_name, "r") as raw_stream:
                with io.TextIOWrapper(raw_stream, encoding="utf-8", errors="ignore", newline="") as text_stream:
                    return _parse_gcode_summary_from_text_lines(text_stream)
    except Exception:
        return {}


def _parse_gcode_summary_from_path(gcode_path: Path) -> dict[str, Any]:
    lowered_name = str(gcode_path.name or "").strip().lower()
    is_gcode_3mf = lowered_name.endswith(".gcode.3mf") or str(gcode_path.suffix or "").lower() == ".3mf"
    if is_gcode_3mf:
        summary = _parse_gcode_summary_from_3mf_path(gcode_path)
        if summary:
            return summary

    try:
        with gcode_path.open("r", encoding="utf-8", errors="ignore") as fh:
            return _parse_gcode_summary_from_text_lines(fh)
    except Exception:
        return {}


def _extract_gcode_summary_from_row(row: sqlite3.Row) -> dict[str, Any]:
    ext = str(row["ext"] or "").lower()
    if not _is_slice_output_ext(ext, str(row["filename"] or "")):
        return {}

    try:
        path = file_disk_path(row)
    except Exception:
        return {}

    if not path.exists() or not path.is_file():
        return {}

    return _parse_gcode_summary_from_path(path)


def _serialize_slice_output_row(row: sqlite3.Row, share_token: Optional[str] = None) -> dict[str, Any]:
    if share_token:
        content_url = url_for("api_share_file_content", token=share_token, file_id=int(row["id"]))
        download_url = url_for("api_share_file_download", token=share_token, file_id=int(row["id"]))
    else:
        content_url = url_for("api_file_content", file_id=int(row["id"]))
        download_url = url_for("api_file_download", file_id=int(row["id"]))

    return {
        "id": int(row["id"]),
        "filename": str(row["filename"] or ""),
        "ext": str(row["ext"] or "").lower(),
        "file_size": int(row["file_size"] or 0),
        "uploaded_at": str(row["uploaded_at"] or ""),
        "content_url": content_url,
        "download_url": download_url,
        # Avoid heavy G-code parsing on every file list refresh.
        # The previous implementation read and scanned G-code files during list serialization,
        # which can cause long response times/timeouts on large folders or network storage.
        "summary": {},
    }


def serialize_file_row(
    row: sqlite3.Row,
    share_token: Optional[str] = None,
    slice_output_row: Optional[sqlite3.Row] = None,
    is_new: bool = False,
) -> dict:
    ext = str(row["ext"] or "").lower()
    is_3d = ext in THREE_D_EXTENSIONS
    is_3d_openable = ext in THREE_D_VIEWER_EXTENSIONS and not _is_slice_output_ext(ext, row["filename"])
    can_slice = (_supports_slicing_for_ext(_effective_file_ext(ext, str(row["filename"] or "")))
                 and not str(row["filename"]).lower().endswith(".gcode.3mf"))
    slice_status = str(row["slice_status"] or "none").strip().lower() or "none"
    # 3MF uses a cached GLB exported from the first populated plate.
    # .lys/.lyt/.pwscene thumbnails are extracted from embedded preview images, not rendered as 3D preview models.
    preview_3d_thumbnail = ext in THUMBABLE_3D_EXTENSIONS and ext not in {".lys", ".lyt", ".pwscene"} and not _is_slice_output_ext(ext, row["filename"])
    thumb_supported = _supports_thumbnail_for_ext(ext)
    thumb_status = str(row["thumb_status"] or "none").strip().lower() or "none"
    thumb_rel = str(row["thumb_rel"] or "").strip()
    has_thumb = bool(thumb_rel)
    external_url = str(_row_value(row, "external_url", "") or "").strip()
    external_source = str(_row_value(row, "external_source", "") or "").strip()
    external_title = str(_row_value(row, "external_title", "") or "").strip()
    external_cover_url = str(_row_value(row, "external_cover_url", "") or "").strip()
    model_link_url = _model_link_url_from_row(row)
    model_link_source = _model_link_source_from_row(row)
    model_link_title = _model_link_title_from_row(row)
    is_external_link = bool(external_url)

    preview_model_url = ""
    if share_token:
        content_url = url_for("api_share_file_content", token=share_token, file_id=int(row["id"]))
        download_url = url_for("api_share_file_download", token=share_token, file_id=int(row["id"]))
        thumb_url = _thumb_url_for_row(
            row,
            "api_share_file_thumb",
            token=share_token,
            file_id=int(row["id"]),
        ) if has_thumb else ""
        if preview_3d_thumbnail:
            if ext in {".glb", ".gltf"}:
                preview_model_url = content_url
            else:
                preview_model_url = url_for("api_share_file_preview_model", token=share_token, file_id=int(row["id"]))
    else:
        content_url = url_for("api_file_content", file_id=int(row["id"]))
        download_url = url_for("api_file_download", file_id=int(row["id"]))
        thumb_url = _thumb_url_for_row(
            row,
            "api_file_thumb",
            file_id=int(row["id"]),
        ) if has_thumb else ""
        if preview_3d_thumbnail:
            if ext in {".glb", ".gltf"}:
                preview_model_url = content_url
            else:
                preview_model_url = url_for("api_file_preview_model", file_id=int(row["id"]))

    return {
        "id": int(row["id"]),
        "folder_path": str(row["folder_path"] or ""),
        "rel_path": str(row["rel_path"] or ""),
        "filename": str(row["filename"] or ""),
        "ext": ext,
        "mime_type": str(row["mime_type"] or "application/octet-stream"),
        "file_size": int(row["file_size"] or 0),
        "uploaded_by": str(row["uploaded_by"] or ""),
        "uploaded_at": str(row["uploaded_at"] or ""),
        "is_new": bool(is_new),
        "note": str(row["note"] or ""),
        "quantity": int(row["quantity"] or 1),
        "scale_up_enabled": bool(int(row["scale_up_enabled"] or 0)),
        "scale_up_value": str(row["scale_up_value"] or ""),
        "scale_up_unit": normalize_scale_up_unit(row["scale_up_unit"]),
        "printed": bool(int(row["printed"] or 0)),
        "printed_at": str(row["printed_at"] or ""),
        "printed_by": str(row["printed_by"] or ""),
        "can_slice": bool(can_slice),
        "slice_status": slice_status,
        "slice_job_id": row["slice_job_id"] if "slice_job_id" in row.keys() else None,
        "slice_error": str(row["slice_error"] or ""),
        "slice_updated_at": str(row["slice_updated_at"] or ""),
        "upload_client_id": str(row["upload_client_id"] or ""),
        "thumb_status": thumb_status,
        "thumb_error": str(row["thumb_error"] or ""),
        "thumb_url": thumb_url,
        "is_3d": is_3d,
        "is_3d_openable": is_3d_openable and not is_external_link,
        "preview_3d_thumbnail": preview_3d_thumbnail,
        "preview_model_url": preview_model_url,
        "thumb_supported": bool(thumb_supported),
        "is_external_link": bool(is_external_link),
        "external_url": external_url,
        "external_source": external_source,
        "external_title": external_title,
        "external_cover_url": external_cover_url,
        "external_payload": _external_link_payload_for_client(row) if (is_external_link or model_link_url) else {},
        "model_link_url": model_link_url,
        "model_link_source": model_link_source,
        "model_link_title": model_link_title,
        "content_url": content_url,
        "download_url": download_url,
        "slice_output": _serialize_slice_output_row(slice_output_row, share_token=share_token) if slice_output_row is not None else None,
    }


def _external_link_payload_for_client(row: sqlite3.Row) -> dict[str, Any]:
    raw_payload = str(_row_value(row, "external_payload_json", "") or "").strip()
    if not raw_payload:
        return {}
    try:
        data = json.loads(raw_payload)
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}

    stats = data.get("stats") if isinstance(data.get("stats"), dict) else {}
    license_data = data.get("license") if isinstance(data.get("license"), dict) else {}
    categories = _unique_strings(data.get("categories") if isinstance(data.get("categories"), list) else [], limit=8)
    cover_url = str(data.get("cover_url") or "").strip()[:1000]
    image_urls = _unique_strings(
        [
            cover_url,
            *(
                [str(item or "").strip() for item in data.get("image_urls")]
                if isinstance(data.get("image_urls"), list)
                else []
            ),
        ],
        limit=12,
    )

    def _normalize_link_item(item: dict[str, Any], fallback_title: str = "Fil") -> dict[str, Any]:
        settings = item.get("settings") if isinstance(item.get("settings"), dict) else {}
        return {
            "id": str(item.get("id") or "").strip(),
            "title": str(item.get("title") or fallback_title).strip()[:180],
            "cover_url": str(item.get("cover_url") or "").strip()[:1000],
            "file_type": str(item.get("file_type") or "").strip()[:40],
            "file_size": _int_from_any(item.get("file_size")),
            "folder": str(item.get("folder") or "").strip()[:180],
            "print_time_seconds": _int_from_any(item.get("print_time_seconds")),
            "weight_g": _int_from_any(item.get("weight_g")),
            "plate_count": _int_from_any(item.get("plate_count")),
            "rating": item.get("rating"),
            "rating_count": _int_from_any(item.get("rating_count")),
            "need_ams": bool(item.get("need_ams")),
            "settings": {
                "layer_height": str(settings.get("layer_height") or "").strip()[:40],
                "nozzle": str(settings.get("nozzle") or "").strip()[:80],
                "wall_loops": str(settings.get("wall_loops") or "").strip()[:40],
                "infill": str(settings.get("infill") or "").strip()[:40],
            },
            "compatible_printers": _unique_strings(
                item.get("compatible_printers") if isinstance(item.get("compatible_printers"), list) else [],
                limit=4,
            ),
        }

    profiles_out: list[dict[str, Any]] = []
    for item in data.get("profiles") if isinstance(data.get("profiles"), list) else []:
        if not isinstance(item, dict):
            continue
        profiles_out.append(_normalize_link_item(item, fallback_title="Fil"))
        if len(profiles_out) >= 12:
            break

    files_out: list[dict[str, Any]] = []
    for item in data.get("files") if isinstance(data.get("files"), list) else []:
        if not isinstance(item, dict):
            continue
        files_out.append(_normalize_link_item(item, fallback_title="Fil"))
        if len(files_out) >= 40:
            break

    if not files_out and profiles_out:
        files_out = list(profiles_out)

    return {
        "source": str(data.get("source") or "").strip()[:80],
        "source_label": str(data.get("source_label") or "").strip()[:120],
        "title": str(data.get("title") or "").strip()[:240],
        "creator": str(data.get("creator") or "").strip()[:180],
        "creator_handle": str(data.get("creator_handle") or "").strip()[:180],
        "cover_url": cover_url,
        "image_urls": image_urls,
        "description": str(data.get("description") or "").strip()[:2500],
        "license": {
            "code": str(license_data.get("code") or "").strip()[:80],
            "label": str(license_data.get("label") or "").strip()[:180],
        },
        "stats": {
            "likes": _int_from_any(stats.get("likes")),
            "downloads": _int_from_any(stats.get("downloads")),
            "prints": _int_from_any(stats.get("prints")),
            "comments": _int_from_any(stats.get("comments")),
            "views": _int_from_any(stats.get("views")),
            "files": _int_from_any(stats.get("files")),
        },
        "categories": categories,
        "files": files_out,
        "files_count": _int_from_any(data.get("files_count"), len(files_out)),
        "files_overview_label": str(data.get("files_overview_label") or "Filer fundet").strip()[:80],
        "files_section_title": str(data.get("files_section_title") or "Filer på linket").strip()[:120],
        "files_empty_text": str(data.get("files_empty_text") or "Ingen filer fundet på linket.").strip()[:180],
        "profiles": profiles_out,
        "profiles_count": _int_from_any(data.get("profiles_count"), len(profiles_out)),
        "profiles_overview_label": str(data.get("profiles_overview_label") or "Profiler fundet").strip()[:80],
        "profiles_section_title": str(data.get("profiles_section_title") or "Printprofiler på linket").strip()[:120],
        "profiles_empty_text": str(data.get("profiles_empty_text") or "Ingen printprofiler fundet på linket.").strip()[:180],
    }


def serialize_file_attachment_row(row: sqlite3.Row) -> dict:
    file_id = int(row["file_id"])
    attachment_id = int(row["id"])
    content_url = url_for("api_file_attachment_content", file_id=file_id, attachment_id=attachment_id)
    return {
        "id": attachment_id,
        "file_id": file_id,
        "original_name": str(row["original_name"] or ""),
        "mime_type": str(row["mime_type"] or "image/jpeg"),
        "file_size": int(row["file_size"] or 0),
        "uploaded_by": str(row["uploaded_by"] or ""),
        "uploaded_at": str(row["uploaded_at"] or ""),
        "content_url": content_url,
    }


def _folder_preview_candidate_clause() -> tuple[str, tuple[str, ...]]:
    thumb_exts = tuple(sorted(THUMBABLE_3D_EXTENSIONS))
    placeholders = ",".join("?" for _ in thumb_exts)
    return (
        f"""
        (
            lower(COALESCE(mime_type,'')) LIKE 'image/%'
            OR (
                lower(COALESCE(ext,'')) IN ({placeholders})
                AND TRIM(COALESCE(thumb_rel,'')) != ''
            )
        )
        """,
        thumb_exts,
    )


def _folder_preview_seed(folder_path: str, bucket: str) -> int:
    digest = hashlib.sha256(f"folder-preview:{bucket}:{folder_path}".encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") % 2_147_483_647


def _parse_preview_file_ids(raw: Any, limit: int) -> list[int]:
    safe_limit = max(0, min(FOLDER_PREVIEW_THUMB_LIMIT, int(limit or FOLDER_PREVIEW_THUMB_LIMIT)))
    if safe_limit <= 0:
        return []

    parsed: Any = raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except Exception:
            return []

    if not isinstance(parsed, list):
        return []

    out: list[int] = []
    seen: set[int] = set()
    for value in parsed:
        try:
            file_id = int(value)
        except Exception:
            continue
        if file_id <= 0 or file_id in seen:
            continue
        seen.add(file_id)
        out.append(file_id)
        if len(out) >= safe_limit:
            break
    return out


def _folder_preview_cached_file_ids(conn: sqlite3.Connection, folder_path: str, limit: int) -> list[int]:
    folder = normalize_folder_path(folder_path)
    if not folder:
        return []
    row = conn.execute(
        "SELECT preview_file_ids_json FROM folders WHERE folder_path=?",
        (folder,),
    ).fetchone()
    if row is None:
        return []
    return _parse_preview_file_ids(str(row["preview_file_ids_json"] or ""), limit)


def _store_folder_preview_cache(conn: sqlite3.Connection, folder_path: str, file_ids: Iterable[int]) -> None:
    folder = normalize_folder_path(folder_path)
    if not folder:
        return

    clean_ids = _parse_preview_file_ids(list(file_ids), FOLDER_PREVIEW_THUMB_LIMIT)
    payload = json.dumps(clean_ids, ensure_ascii=False)
    now = now_iso()

    existing = conn.execute(
        "SELECT preview_file_ids_json, preview_locked_at FROM folders WHERE folder_path=?",
        (folder,),
    ).fetchone()

    if existing is not None:
        existing_ids = _parse_preview_file_ids(str(existing["preview_file_ids_json"] or ""), FOLDER_PREVIEW_THUMB_LIMIT)
        existing_locked_at = str(existing["preview_locked_at"] or "").strip()
        if existing_ids == clean_ids and existing_locked_at:
            return
    else:
        conn.execute(
            """
            INSERT OR IGNORE INTO folders(
                folder_path,
                owner_user_id,
                folder_kind,
                preview_file_ids_json,
                preview_locked_at,
                created_at
            )
            VALUES(?,?,?,?,?,?)
            """,
            (folder, None, FOLDER_KIND_USER, payload, now, now),
        )

    conn.execute(
        """
        UPDATE folders
        SET preview_file_ids_json=?,
            preview_locked_at=CASE
                WHEN preview_locked_at IS NULL OR TRIM(preview_locked_at)='' THEN ?
                ELSE preview_locked_at
            END
        WHERE folder_path=?
        """,
        (payload, now, folder),
    )
    conn.commit()


def _row_is_folder_preview_candidate(row: sqlite3.Row) -> bool:
    ext = str(row["ext"] or "").strip().lower()
    filename = str(row["filename"] or "").strip()
    if _is_slice_output_ext(ext, filename):
        return False

    mime = str(row["mime_type"] or "").strip().lower()
    if mime.startswith("image/"):
        return True
    thumb_rel = str(row["thumb_rel"] or "").strip()
    return ext in THUMBABLE_3D_EXTENSIONS and bool(thumb_rel)


def _row_in_folder_preview_scope(row: sqlite3.Row, folder_path: str) -> bool:
    folder = normalize_folder_path(folder_path)
    file_folder = normalize_folder_path(str(row["folder_path"] or ""))
    if not folder:
        return True
    return file_folder == folder or file_folder.startswith(folder + "/")


def _folder_preview_rows_from_ids(conn: sqlite3.Connection, folder_path: str, file_ids: Iterable[int]) -> list[sqlite3.Row]:
    ids = _parse_preview_file_ids(list(file_ids), FOLDER_PREVIEW_THUMB_LIMIT)
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT * FROM files WHERE id IN ({placeholders})",
        tuple(ids),
    ).fetchall()
    row_by_id = {int(row["id"]): row for row in rows}

    selected: list[sqlite3.Row] = []
    for file_id in ids:
        row = row_by_id.get(int(file_id))
        if row is None:
            continue
        if not _row_in_folder_preview_scope(row, folder_path):
            continue
        if not _row_is_folder_preview_candidate(row):
            continue
        selected.append(row)
    return selected


def _folder_preview_seeded_rows(
    conn: sqlite3.Connection,
    folder_path: str,
    limit: int,
    *,
    exclude_ids: Optional[set[int]] = None,
) -> list[sqlite3.Row]:
    safe_limit = max(0, min(FOLDER_PREVIEW_THUMB_LIMIT, int(limit or FOLDER_PREVIEW_THUMB_LIMIT)))
    if safe_limit <= 0:
        return []

    folder = normalize_folder_path(folder_path)
    candidate_clause, candidate_params = _folder_preview_candidate_clause()
    order_sql = "((id * 1103515245 + ?) % 2147483647), id"
    excluded = {int(v) for v in (exclude_ids or set()) if int(v) > 0}

    selected: list[sqlite3.Row] = []
    selected_ids: set[int] = set()

    def add_rows(rows: Iterable[sqlite3.Row]) -> None:
        for row in rows:
            if len(selected) >= safe_limit:
                return
            file_id = int(row["id"] or 0)
            if file_id <= 0 or file_id in excluded or file_id in selected_ids:
                continue
            if not _row_is_folder_preview_candidate(row):
                continue
            selected.append(row)
            selected_ids.add(file_id)

    query_limit = max(safe_limit * 3, safe_limit + len(excluded) + 12)
    direct_rows = conn.execute(
        f"""
        SELECT *
        FROM files
        WHERE folder_path=?
          AND {candidate_clause}
        ORDER BY {order_sql}
        LIMIT ?
        """,
        (
            folder,
            *candidate_params,
            _folder_preview_seed(folder, "direct"),
            query_limit,
        ),
    ).fetchall()
    add_rows(direct_rows)

    if len(selected) >= safe_limit:
        return selected

    if folder:
        descendant_where = "folder_path LIKE ?"
        descendant_params: tuple[Any, ...] = (f"{folder}/%",)
    else:
        descendant_where = "folder_path != ''"
        descendant_params = ()

    remaining = safe_limit - len(selected)
    descendant_limit = max(remaining * 3, remaining + len(excluded) + len(selected_ids) + 12)
    descendant_rows = conn.execute(
        f"""
        SELECT *
        FROM files
        WHERE {descendant_where}
          AND {candidate_clause}
        ORDER BY {order_sql}
        LIMIT ?
        """,
        (
            *descendant_params,
            *candidate_params,
            _folder_preview_seed(folder, "descendant"),
            descendant_limit,
        ),
    ).fetchall()
    add_rows(descendant_rows)
    return selected


def _append_accessible_preview_rows(
    out: list[sqlite3.Row],
    user: User,
    rows: Iterable[sqlite3.Row],
    limit: int,
) -> None:
    for row in rows:
        if len(out) >= limit:
            return
        if not user_can_access_file(user, row, "view"):
            continue
        out.append(row)


def folder_preview_file_rows(conn: sqlite3.Connection, user: User, folder_path: str, limit: int = FOLDER_PREVIEW_THUMB_LIMIT) -> list[sqlite3.Row]:
    folder = normalize_folder_path(folder_path)
    if _is_print_ready_project_files_folder_path(folder):
        return []
    safe_limit = max(1, min(FOLDER_PREVIEW_THUMB_LIMIT, int(limit or FOLDER_PREVIEW_THUMB_LIMIT)))

    cached_ids = _folder_preview_cached_file_ids(conn, folder, safe_limit)
    locked_rows = _folder_preview_rows_from_ids(conn, folder, cached_ids)
    locked_row_ids = [int(row["id"] or 0) for row in locked_rows if int(row["id"] or 0) > 0]

    if len(locked_rows) < safe_limit:
        refill_rows = _folder_preview_seeded_rows(
            conn,
            folder,
            safe_limit - len(locked_rows),
            exclude_ids=set(locked_row_ids),
        )
        if refill_rows:
            locked_rows.extend(refill_rows)
            locked_row_ids = [int(row["id"] or 0) for row in locked_rows if int(row["id"] or 0) > 0]

    if folder:
        if locked_row_ids and locked_row_ids != cached_ids:
            _store_folder_preview_cache(conn, folder, locked_row_ids)
        elif cached_ids and not locked_row_ids:
            _store_folder_preview_cache(conn, folder, [])

    selected: list[sqlite3.Row] = []
    _append_accessible_preview_rows(selected, user, locked_rows, safe_limit)
    return selected


def _parse_positive_int_list(raw: Any) -> list[int]:
    if not isinstance(raw, list):
        return []
    out: list[int] = []
    seen: set[int] = set()
    for value in raw:
        try:
            item_id = int(value)
        except Exception:
            continue
        if item_id <= 0 or item_id in seen:
            continue
        seen.add(item_id)
        out.append(item_id)
    return out


def _project_display_path(owner_home_folder: str, folder_path: str, filename: str) -> str:
    _ = filename
    home = normalize_folder_path(owner_home_folder)
    folder = normalize_folder_path(folder_path)
    return folder or home or "."


def _print_ready_display_path(project_row: sqlite3.Row, file_row: sqlite3.Row) -> str:
    home = normalize_folder_path(str(project_row["owner_home_folder"] or ""))
    stored = normalize_folder_path(str(file_row["display_path"] or ""))
    folder = normalize_folder_path(str(file_row["folder_path"] or ""))
    if stored and stored != ".":
        if home and (stored == home or stored.startswith(home + "/")):
            return stored
        if home:
            return normalize_folder_path(f"{home}/{stored}")
        return stored
    return folder or home or "."


def _safe_zip_arcname(*parts: str) -> str:
    segments: list[str] = []
    for part in parts:
        text = str(part or "").replace("\\", "/").strip().strip("/")
        if not text:
            continue
        for segment in text.split("/"):
            clean = sanitize_filename(segment)
            if clean and clean not in {".", ".."}:
                segments.append(clean)
    return "/".join(segments) or "fil"


def _print_ready_quantity_from_row(file_row: sqlite3.Row) -> int:
    try:
        return max(1, int(file_row["quantity"] or 1))
    except Exception:
        return 1


def _print_ready_download_filename(file_row: sqlite3.Row) -> str:
    quantity = _print_ready_quantity_from_row(file_row)
    original_name = sanitize_filename(str(file_row["filename"] or "fil"))
    if not original_name:
        original_name = "fil"
    # Avoid stacking prefixes if the source filename already starts with "Nx " format.
    base_name = re.sub(r"^\s*\d+\s*[xX]\s+", "", original_name).strip() or original_name
    prefixed = sanitize_filename(f"{quantity}x {base_name}")
    return prefixed or f"{quantity}x {base_name}"


def _selected_download_rows(
    user: User,
    raw_file_ids: Any,
    raw_folder_paths: Any,
) -> tuple[list[sqlite3.Row], list[str], list[int]]:
    file_ids = _parse_positive_int_list(raw_file_ids)
    folder_paths = _collapse_folder_prefixes(raw_folder_paths if isinstance(raw_folder_paths, list) else [])

    if not file_ids and not folder_paths:
        raise ValueError("Vælg mindst én fil eller mappe")

    for folder in folder_paths:
        if not permission_allows(permission_for_user_folder(user, folder), "view"):
            raise PermissionError(f"Ingen adgang til mappe: {folder}")

    selected_rows: list[sqlite3.Row] = []
    with closing(get_conn()) as conn:
        if folder_paths:
            folder_where, folder_params = _folder_clauses(folder_paths)
            selected_rows.extend(
                conn.execute(
                    f"SELECT * FROM files WHERE {folder_where}",
                    tuple(folder_params),
                ).fetchall()
            )
        if file_ids:
            placeholders = ",".join("?" for _ in file_ids)
            selected_rows.extend(
                conn.execute(
                    f"SELECT * FROM files WHERE id IN ({placeholders})",
                    tuple(file_ids),
                ).fetchall()
            )

    rows_by_id: dict[int, sqlite3.Row] = {}
    for row in selected_rows:
        fid = int(row["id"])
        if fid in rows_by_id:
            continue
        if not user_can_access_file(user, row, "view"):
            raise PermissionError("Ingen adgang til en eller flere filer")
        rows_by_id[fid] = row

    rows = sorted(
        rows_by_id.values(),
        key=lambda r: (str(r["folder_path"] or "").lower(), str(r["filename"] or "").lower(), int(r["id"])),
    )
    if not rows:
        raise ValueError("Der blev ikke fundet nogen filer i det valgte")
    return rows, folder_paths, file_ids


def _selected_download_zip_name(folder_paths: list[str], file_ids: list[int], rows: list[sqlite3.Row]) -> str:
    stamp = now_local().strftime("%Y%m%d-%H%M")
    if len(folder_paths) == 1 and not file_ids:
        folder_name = sanitize_filename(Path(folder_paths[0]).name or "mappe")
        return sanitize_filename(f"{folder_name}-{stamp}.zip")
    if len(file_ids) == 1 and not folder_paths and len(rows) > 1:
        file_name = sanitize_filename(Path(str(rows[0]["filename"] or "filer")).stem or "filer")
        return sanitize_filename(f"{file_name}-{stamp}.zip")
    return sanitize_filename(f"valgte-filer-{stamp}.zip")


def build_selected_files_zip(rows: list[sqlite3.Row], base_folder: str = "") -> bytes:
    out = io.BytesIO()
    used_names: set[str] = set()
    wrote_count = 0
    link_summary_lines: list[str] = []
    normalized_base = normalize_folder_path(base_folder)

    def unique_name(name: str) -> str:
        base = name
        stem = str(Path(base).with_suffix(""))
        suffix = Path(base).suffix
        idx = 1
        while base in used_names:
            idx += 1
            base = f"{stem}_{idx}{suffix}"
        used_names.add(base)
        return base

    def relative_folder(folder_path: str) -> str:
        folder = normalize_folder_path(folder_path)
        if normalized_base and folder == normalized_base:
            return ""
        if normalized_base and folder.startswith(normalized_base + "/"):
            return folder[len(normalized_base) + 1 :]
        return folder

    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for row in rows:
            folder = relative_folder(str(row["folder_path"] or ""))
            filename = sanitize_filename(str(row["filename"] or "fil"))
            arcname = unique_name(_safe_zip_arcname(folder, filename))
            wrote_file = False
            try:
                path = file_disk_path(row)
                if path.exists() and path.is_file():
                    zf.write(path, arcname)
                    wrote_file = True
                    wrote_count += 1
            except Exception:
                pass

            external_url = _external_link_url_from_row(row)
            if external_url:
                if not wrote_file:
                    shortcut_name = sanitize_filename(f"{Path(filename).stem or 'link'}.url")
                    shortcut_arc = unique_name(_safe_zip_arcname(folder, shortcut_name))
                    zf.writestr(shortcut_arc, f"[InternetShortcut]\nURL={external_url}\n")
                    wrote_count += 1
                link_summary_lines.extend(
                    [
                        f"Fil: {filename}",
                        f"Mappe: {folder or '.'}",
                        f"URL: {external_url}",
                        "",
                    ]
                )

        if link_summary_lines:
            zf.writestr(unique_name(_safe_zip_arcname("links.txt")), "\n".join(link_summary_lines).rstrip() + "\n")

    if wrote_count <= 0:
        raise FileNotFoundError("Ingen downloadbare filer blev fundet")
    return out.getvalue()


def _selected_print_ready_rows(
    user: User,
    raw_file_ids: Any,
    raw_folder_paths: Any,
    raw_excluded_file_ids: Any = None,
    raw_excluded_folder_paths: Any = None,
) -> tuple[list[sqlite3.Row], list[str], list[int]]:
    file_ids = _parse_positive_int_list(raw_file_ids)
    folder_paths = _collapse_folder_prefixes(raw_folder_paths if isinstance(raw_folder_paths, list) else [])
    excluded_file_ids = set(_parse_positive_int_list(raw_excluded_file_ids))
    excluded_folder_paths = _collapse_folder_prefixes(raw_excluded_folder_paths if isinstance(raw_excluded_folder_paths, list) else [])
    direct_file_ids = set(file_ids)

    if not file_ids and not folder_paths:
        raise ValueError("Vælg mindst én fil eller mappe")

    for folder in folder_paths:
        if not permission_allows(permission_for_user_folder(user, folder), "view"):
            raise PermissionError(f"Ingen adgang til mappe: {folder}")

    selected_rows: list[sqlite3.Row] = []
    with closing(get_conn()) as conn:
        if folder_paths:
            folder_where, folder_params = _folder_clauses(folder_paths)
            selected_rows.extend(
                conn.execute(
                    f"SELECT * FROM files WHERE {folder_where}",
                    tuple(folder_params),
                ).fetchall()
            )
        if file_ids:
            placeholders = ",".join("?" for _ in file_ids)
            selected_rows.extend(
                conn.execute(
                    f"SELECT * FROM files WHERE id IN ({placeholders})",
                    tuple(file_ids),
                ).fetchall()
            )

    rows_by_id: dict[int, sqlite3.Row] = {}
    for row in selected_rows:
        fid = int(row["id"])
        if fid in rows_by_id:
            continue
        if _is_print_ready_project_files_folder_path(str(row["folder_path"] or "")):
            continue
        if not user_can_access_file(user, row, "view"):
            raise PermissionError("Ingen adgang til en eller flere filer")
        if fid not in direct_file_ids:
            folder = normalize_folder_path(str(row["folder_path"] or ""))
            if fid in excluded_file_ids:
                continue
            if any(folder == excluded or folder.startswith(excluded + "/") for excluded in excluded_folder_paths):
                continue
        rows_by_id[fid] = row

    rows = sorted(
        rows_by_id.values(),
        key=lambda r: (str(r["folder_path"] or "").lower(), str(r["filename"] or "").lower(), int(r["id"])),
    )
    if not rows:
        raise ValueError("Der blev ikke fundet nogen filer i det valgte")
    return rows, folder_paths, file_ids


def _print_ready_title(folder_paths: list[str], file_ids: list[int]) -> str:
    stamp = now_local().strftime("%Y-%m-%d %H:%M")
    if len(folder_paths) == 1 and not file_ids:
        return f"Klar til print: {folder_paths[0]}"
    if len(folder_paths) > 1 and not file_ids:
        return f"Klar til print: {len(folder_paths)} mapper"
    if file_ids and not folder_paths:
        return f"Klar til print: {len(file_ids)} filer"
    return f"Klar til print: blandet valg {stamp}"


def _print_ready_selected_summary(folder_paths: list[str], file_ids: list[int]) -> str:
    parts: list[str] = []
    if folder_paths:
        parts.append("Mapper: " + ", ".join(folder_paths[:8]))
        if len(folder_paths) > 8:
            parts.append(f"+{len(folder_paths) - 8} mapper")
    if file_ids:
        parts.append(f"Direkte valgte filer: {len(file_ids)}")
    return " | ".join(parts)


def _print_ready_owner_for_selection(actor: User, rows: list[sqlite3.Row]) -> User:
    if not actor.is_admin:
        return actor
    if not rows:
        return actor

    def owner_can_view_all(owner: User) -> bool:
        return all(user_can_access_file(owner, row, "view") for row in rows)

    with closing(get_conn()) as conn:
        user_rows = conn.execute(
            "SELECT id, username, first_name, last_initial, language, role, home_folder FROM users"
        ).fetchall()

    def user_from_row(user_row: sqlite3.Row) -> Optional[User]:
        return row_to_user(user_row)

    def owner_from_folder_path(folder_path: str) -> Optional[User]:
        folder = normalize_folder_path(folder_path)
        if not folder:
            return None

        home_matches: list[tuple[int, User]] = []
        for user_row in user_rows:
            owner = user_from_row(user_row)
            if owner is None:
                continue
            home = normalize_folder_path(str(user_row["home_folder"] or ""))
            if home and (folder == home or folder.startswith(home + "/")):
                home_matches.append((len(home), owner))
        if home_matches:
            return max(home_matches, key=lambda item: item[0])[1]

        parts = [part for part in folder.split("/") if part]
        if len(parts) < 2 or parts[0].lower() != "users":
            return None

        folder_user_segment = str(parts[1] or "").strip()
        if not folder_user_segment:
            return None

        candidate_names = {
            folder_user_segment.casefold(),
            re.sub(r"\s*\(.*\)\s*$", "", folder_user_segment).strip().casefold(),
        }
        candidate_names = {name for name in candidate_names if name}

        for user_row in user_rows:
            owner = user_from_row(user_row)
            if owner is None:
                continue
            username = str(user_row["username"] or "").strip()
            first_name = str(_row_value(user_row, "first_name", "") or "")
            last_initial = str(_row_value(user_row, "last_initial", "") or "")
            user_id = int(user_row["id"] or 0)
            known_names = {
                username.casefold(),
                username_to_folder_slug(username, user_id).casefold(),
                user_profile_folder_segment(username, first_name, last_initial, user_id).casefold(),
            }
            if candidate_names.intersection(known_names):
                return owner

        return None

    folder_owner_ids: set[int] = set()
    folder_owner_by_id: dict[int, User] = {}
    for row in rows:
        owner = owner_from_folder_path(str(row["folder_path"] or ""))
        if owner is None:
            folder_owner_ids.clear()
            folder_owner_by_id.clear()
            break
        folder_owner_ids.add(int(owner.id))
        folder_owner_by_id[int(owner.id)] = owner

    if len(folder_owner_ids) == 1:
        owner = folder_owner_by_id[next(iter(folder_owner_ids))]
        if owner_can_view_all(owner):
            return owner

    uploaded_by_values: dict[str, str] = {}
    for row in rows:
        raw_name = str(row["uploaded_by"] or "").strip()
        normalized = _normalize_actor_identity(raw_name)
        if not normalized:
            uploaded_by_values = {}
            break
        uploaded_by_values.setdefault(normalized, raw_name)

    if len(uploaded_by_values) == 1:
        candidate_name = next(iter(uploaded_by_values.values()))
        owner = fetch_user_by_username_casefold(candidate_name)
        if owner is not None and owner_can_view_all(owner):
            return owner

    return actor


def normalize_print_ready_project_name(raw: Any) -> str:
    clean = sanitize_folder_segment(str(raw or ""), fallback="")
    clean = re.sub(r"\s+", " ", clean).strip()
    if not clean:
        raise ValueError("Indtast et projekt navn")
    return clean[:120].rstrip(". ") or "Projekt"


def _row_value(row: sqlite3.Row, key: str, default: Any = "") -> Any:
    try:
        if key in row.keys():
            return row[key]
    except Exception:
        pass
    return default


def _project_files_folder_parent(project_row: sqlite3.Row) -> str:
    home = normalize_folder_path(str(project_row["owner_home_folder"] or ""))
    if not home:
        home = normalize_folder_path(
            f"users/{username_to_folder_slug(str(project_row['owner_username'] or ''), int(project_row['owner_user_id'] or 0))}"
        )
    return normalize_folder_path(f"{home}/{PRINT_READY_PROJECT_FILES_FOLDER_NAME}")


def _folder_path_is_taken(folder_path: str) -> bool:
    folder = normalize_folder_path(folder_path)
    if not folder:
        return False
    try:
        _, abs_folder = folder_abs_path(folder)
        if abs_folder.exists():
            return True
    except Exception:
        return True
    with closing(get_conn()) as conn:
        row = conn.execute(
            """
            SELECT 1 AS found
            FROM folders
            WHERE folder_path=?
            UNION ALL
            SELECT 1 AS found
            FROM print_ready_projects
            WHERE project_files_folder_path=?
            LIMIT 1
            """,
            (folder, folder),
        ).fetchone()
    return row is not None


def _unique_project_files_folder_path(project_row: sqlite3.Row, project_name: str) -> str:
    parent = _project_files_folder_parent(project_row)
    fallback = f"Projekt {int(project_row['id'] or 0)}"
    base_segment = sanitize_folder_segment(project_name, fallback=fallback)
    candidate = normalize_folder_path(f"{parent}/{base_segment}")
    if not _folder_path_is_taken(candidate):
        return candidate

    for index in range(2, 1000):
        suffix = f"-{index}"
        max_base_len = max(1, 120 - len(suffix))
        segment = sanitize_folder_segment(base_segment[:max_base_len].rstrip(". "), fallback=fallback)
        candidate = normalize_folder_path(f"{parent}/{segment}{suffix}")
        if not _folder_path_is_taken(candidate):
            return candidate
    return normalize_folder_path(f"{parent}/{base_segment}-{secrets.token_hex(4)}")


def ensure_print_ready_project_files_folder(
    project_row: sqlite3.Row,
    project_name: Optional[str] = None,
    persist: bool = True,
) -> str:
    stored = normalize_folder_path(str(_row_value(project_row, "project_files_folder_path", "") or ""))
    folder = stored
    if not folder:
        name_source = project_name if project_name is not None else str(project_row["title"] or "")
        try:
            clean_name = normalize_print_ready_project_name(name_source)
        except ValueError:
            clean_name = f"Projekt {int(project_row['id'] or 0)}"
        folder = _unique_project_files_folder_path(project_row, clean_name)

    owner_user_id = int(project_row["owner_user_id"] or 0)
    ensure_upload_folder_hierarchy(folder, owner_user_id=owner_user_id if owner_user_id > 0 else None)
    if persist and folder != stored:
        with closing(get_conn()) as conn:
            conn.execute(
                "UPDATE print_ready_projects SET project_files_folder_path=? WHERE id=?",
                (folder, int(project_row["id"] or 0)),
            )
            conn.commit()
    return folder


def create_print_ready_project(
    user: User,
    rows: list[sqlite3.Row],
    folder_paths: list[str],
    file_ids: list[int],
    actor_username: Optional[str] = None,
) -> int:
    home_folder = ensure_user_storage_ready(user)
    title = _print_ready_title(folder_paths, file_ids)
    summary = _print_ready_selected_summary(folder_paths, file_ids)
    actor = str(actor_username or user.username or "").strip()
    with closing(get_conn()) as conn:
        cur = conn.execute(
            """
            INSERT INTO print_ready_projects(
                owner_user_id, owner_username, owner_home_folder,
                title, selected_summary, status, created_by, created_at
            ) VALUES(?,?,?,?,?,?,?,?)
            """,
            (
                int(user.id),
                str(user.username or ""),
                home_folder,
                title,
                summary,
                "draft",
                str(user.username or ""),
                now_iso(),
            ),
        )
        project_id = int(cur.lastrowid)
        for index, row in enumerate(rows, start=1):
            folder = normalize_folder_path(str(row["folder_path"] or ""))
            filename = str(row["filename"] or "")
            display_path = _project_display_path(home_folder, folder, filename)
            conn.execute(
                """
                INSERT INTO print_ready_project_files(
                    project_id, file_id, folder_path, rel_path, display_path,
                    filename, note, quantity, scale_up_enabled, scale_up_value,
                    scale_up_unit, file_size, sort_order
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    project_id,
                    int(row["id"]),
                    folder,
                    str(row["rel_path"] or ""),
                    display_path,
                    filename,
                    "",
                    1,
                    0,
                    "",
                    "%",
                    int(row["file_size"] or 0),
                    index,
                ),
            )
        conn.commit()

    log_activity(
        kind="print-ready",
        action="create",
        message=(
            f"Klar til print oprettet for {user.username} med {len(rows)} filer."
            if actor and not _same_actor_identity(actor, user.username)
            else f"Klar til print oprettet med {len(rows)} filer."
        ),
        level="info",
        folder_path=folder_paths[0] if folder_paths else str(rows[0]["folder_path"] or ""),
        target=title,
        actor=actor or str(user.username or ""),
    )
    return project_id


def clone_print_ready_project_for_resend(project_row: sqlite3.Row, actor_username: str) -> int:
    source_project_id = int(project_row["id"] or 0)
    actor = str(actor_username or "").strip()
    with closing(get_conn()) as conn:
        source_files = conn.execute(
            """
            SELECT *
            FROM print_ready_project_files
            WHERE project_id=?
            ORDER BY sort_order, id
            """,
            (source_project_id,),
        ).fetchall()
        if not source_files:
            raise ValueError("Projektet indeholder ingen filer")

        cur = conn.execute(
            """
            INSERT INTO print_ready_projects(
                owner_user_id, owner_username, owner_home_folder,
                title, selected_summary, status, project_files_folder_path, created_by, created_at
            ) VALUES(?,?,?,?,?,?,?,?,?)
            """,
            (
                int(project_row["owner_user_id"] or 0),
                str(project_row["owner_username"] or ""),
                str(project_row["owner_home_folder"] or ""),
                str(project_row["title"] or ""),
                str(project_row["selected_summary"] or ""),
                "ready",
                "",
                actor,
                now_iso(),
            ),
        )
        new_project_id = int(cur.lastrowid)
        file_ids_to_reset: list[int] = []
        for row in source_files:
            file_id = int(row["file_id"] or 0)
            if file_id > 0:
                file_ids_to_reset.append(file_id)
            conn.execute(
                """
                INSERT INTO print_ready_project_files(
                    project_id, file_id, folder_path, rel_path, display_path,
                    filename, note, quantity, scale_up_enabled, scale_up_value,
                    scale_up_unit, file_size, sort_order
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    new_project_id,
                    file_id,
                    str(row["folder_path"] or ""),
                    str(row["rel_path"] or ""),
                    str(row["display_path"] or ""),
                    str(row["filename"] or ""),
                    str(row["note"] or ""),
                    max(1, int(row["quantity"] or 1)),
                    int(row["scale_up_enabled"] or 0),
                    str(row["scale_up_value"] or ""),
                    normalize_scale_up_unit(row["scale_up_unit"]),
                    int(row["file_size"] or 0),
                    int(row["sort_order"] or 0),
                ),
            )

        _set_files_printed_state(conn, file_ids_to_reset, False, actor)
        conn.commit()

    new_project = _fetch_print_ready_project(new_project_id)
    if new_project is not None:
        new_folder = ensure_print_ready_project_files_folder(new_project, str(new_project["title"] or "Projekt"))
        with closing(get_conn()) as conn:
            source_assets = _print_ready_project_asset_rows(conn, source_project_id)
        for asset in source_assets:
            original_name = sanitize_filename(str(asset["original_name"] or "projektfil"))
            ext = str(Path(original_name).suffix or Path(str(asset["rel_name"] or "")).suffix or "").lower()
            if ext not in PRINT_READY_PROJECT_FILE_ALLOWED_EXTS:
                continue

            source_path: Optional[Path] = None
            file_id = int(_row_value(asset, "file_id", 0) or 0)
            if file_id > 0:
                with closing(get_conn()) as conn:
                    source_file = conn.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
                if source_file is not None:
                    try:
                        source_path = file_disk_path(source_file)
                    except Exception:
                        source_path = None
                    original_name = sanitize_filename(str(source_file["filename"] or original_name))
            if source_path is None:
                try:
                    source_path = _print_ready_project_upload_abs_path_from_rel(str(asset["rel_name"] or ""))
                except Exception:
                    source_path = None
            if source_path is None or not source_path.exists() or not source_path.is_file():
                continue

            tmp_path = DATA_DIR / f"print-ready-project-copy-{secrets.token_hex(16)}{ext}"
            try:
                shutil.copy2(source_path, tmp_path)
                copied_file = commit_uploaded_file(
                    tmp_path,
                    new_folder,
                    original_name,
                    actor,
                    None,
                )
                copied_file_id = int(copied_file["id"] or 0)
                copied_name = str(copied_file["filename"] or original_name)
                copied_rel = str(copied_file["rel_path"] or upload_relative_path(new_folder, copied_name))
                copied_size = int(copied_file["file_size"] or 0)
                copied_mime = str(copied_file["mime_type"] or guess_mime(copied_name, Path(copied_name).suffix.lower()))
                with closing(get_conn()) as conn:
                    conn.execute(
                        """
                        INSERT INTO print_ready_project_assets(
                            project_id, file_id, rel_name, original_name, mime_type, file_size, uploaded_by, uploaded_at
                        ) VALUES(?,?,?,?,?,?,?,?)
                        """,
                        (
                            new_project_id,
                            copied_file_id,
                            copied_rel,
                            copied_name,
                            copied_mime,
                            copied_size,
                            actor,
                            now_iso(),
                        ),
                    )
                    conn.commit()
            except Exception:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass

    log_activity(
        kind="print-ready",
        action="resend",
        message=f"Færdigt projekt sendt til print igen: {source_project_id} -> {new_project_id}",
        level="info",
        folder_path=str(project_row["owner_home_folder"] or ""),
        target=str(project_row["title"] or f"Projekt #{source_project_id}"),
        actor=actor,
    )
    return new_project_id


def _fetch_print_ready_project(project_id: int) -> Optional[sqlite3.Row]:
    with closing(get_conn()) as conn:
        return conn.execute(
            "SELECT * FROM print_ready_projects WHERE id=?",
            (int(project_id),),
        ).fetchone()


def _can_access_print_ready_project(project_row: sqlite3.Row) -> bool:
    if current_user.is_admin:
        return True
    return int(project_row["owner_user_id"] or 0) == int(current_user.id)


def _print_ready_file_rows(conn: sqlite3.Connection, project_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT
            pf.*,
            f.ext AS current_ext,
            f.mime_type AS current_mime_type,
            f.uploaded_at AS current_uploaded_at,
            f.uploaded_by AS current_uploaded_by,
            f.printed AS current_printed,
            f.printed_at AS current_printed_at,
            f.printed_by AS current_printed_by,
            f.thumb_status AS current_thumb_status,
            f.thumb_rel AS current_thumb_rel,
            f.thumb_updated_at AS current_thumb_updated_at,
            f.external_url AS current_external_url,
            f.external_source AS current_external_source,
            f.external_title AS current_external_title,
            f.external_cover_url AS current_external_cover_url,
            f.model_link_url AS current_model_link_url,
            f.model_link_source AS current_model_link_source,
            f.model_link_title AS current_model_link_title
        FROM print_ready_project_files pf
        LEFT JOIN files f ON f.id = pf.file_id
        WHERE pf.project_id=?
        ORDER BY pf.sort_order, pf.id
        """,
        (int(project_id),),
    ).fetchall()


def _attachment_rows_for_files(conn: sqlite3.Connection, file_ids: list[int]) -> dict[int, list[sqlite3.Row]]:
    out: dict[int, list[sqlite3.Row]] = {int(fid): [] for fid in file_ids}
    if not file_ids:
        return out
    placeholders = ",".join("?" for _ in file_ids)
    rows = conn.execute(
        f"""
        SELECT id, file_id, rel_name, original_name, mime_type, file_size, uploaded_by, uploaded_at
        FROM file_attachments
        WHERE file_id IN ({placeholders})
        ORDER BY file_id, uploaded_at, id
        """,
        tuple(file_ids),
    ).fetchall()
    for row in rows:
        out.setdefault(int(row["file_id"]), []).append(row)
    return out


def _print_ready_project_asset_rows(conn: sqlite3.Connection, project_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT id, project_id, file_id, rel_name, original_name, mime_type, file_size, uploaded_by, uploaded_at
        FROM print_ready_project_assets
        WHERE project_id=?
        ORDER BY uploaded_at DESC, id DESC
        """,
        (int(project_id),),
    ).fetchall()


def serialize_print_ready_project_asset_row(row: sqlite3.Row) -> dict:
    project_id = int(row["project_id"] or 0)
    asset_id = int(row["id"] or 0)
    return {
        "id": asset_id,
        "project_id": project_id,
        "file_id": int(_row_value(row, "file_id", 0) or 0),
        "original_name": str(row["original_name"] or ""),
        "mime_type": str(row["mime_type"] or "application/octet-stream"),
        "file_size": int(row["file_size"] or 0),
        "uploaded_by": str(row["uploaded_by"] or ""),
        "uploaded_at": str(row["uploaded_at"] or ""),
        "uploaded_at_display": format_local_datetime(row["uploaded_at"]),
        "download_url": url_for("api_admin_print_ready_project_asset_download", project_id=project_id, asset_id=asset_id),
    }


def serialize_print_ready_project(
    project_row: sqlite3.Row,
    file_rows: Optional[list[sqlite3.Row]] = None,
    attachment_map: Optional[dict[int, list[sqlite3.Row]]] = None,
    project_asset_rows: Optional[list[sqlite3.Row]] = None,
) -> dict:
    project_id = int(project_row["id"])
    files: list[dict] = []
    total_quantity = 0
    printed_file_count = 0
    sms_state = _project_sms_state(project_row)
    if file_rows is not None:
        attachment_map = attachment_map or {}
        project_status = str(project_row["status"] or "ready").strip().lower()
        for row in file_rows:
            file_id = int(row["file_id"])
            ext = str(_row_value(row, "current_ext", "") or "").strip().lower()
            if not ext:
                ext = str(Path(str(row["filename"] or "")).suffix or "").strip().lower()
            quantity = max(1, int(row["quantity"] or 1))
            try:
                raw_printed_quantity = int(_row_value(row, "printed_quantity", 0) or 0)
            except Exception:
                raw_printed_quantity = 0
            is_fully_printed_from_file = bool(int(_row_value(row, "current_printed", 0) or 0))
            if project_status == "completed":
                printed_quantity = quantity
            else:
                printed_quantity = max(0, min(quantity, raw_printed_quantity))
                if printed_quantity <= 0 and is_fully_printed_from_file:
                    printed_quantity = quantity
            is_printed = printed_quantity >= quantity
            external_url = _print_ready_external_url(row)
            is_external_link = bool(external_url)
            is_3d = ext in THREE_D_EXTENSIONS
            is_3d_openable = ext in THREE_D_VIEWER_EXTENSIONS and not _is_slice_output_ext(ext, row["filename"])
            thumb_status = str(_row_value(row, "current_thumb_status", "none") or "none").strip().lower() or "none"
            thumb_rel = str(_row_value(row, "current_thumb_rel", "") or "").strip()
            has_thumb = bool(thumb_rel)
            download_name = _print_ready_download_filename(row)
            total_quantity += quantity
            if is_printed:
                printed_file_count += 1
            attachments = [serialize_file_attachment_row(a) for a in attachment_map.get(file_id, [])]
            files.append(
                {
                    "id": int(row["id"]),
                    "file_id": file_id,
                    "folder_path": str(row["folder_path"] or ""),
                    "display_path": _print_ready_display_path(project_row, row),
                    "filename": str(row["filename"] or ""),
                    "display_name": _print_ready_display_name(row),
                    "ext": ext,
                    "mime_type": str(_row_value(row, "current_mime_type", "") or "application/octet-stream"),
                    "note": str(row["note"] or ""),
                    "quantity": quantity,
                    "printed_quantity": printed_quantity,
                    "scale_up_enabled": bool(int(row["scale_up_enabled"] or 0)),
                    "scale_up_value": str(row["scale_up_value"] or ""),
                    "scale_up_unit": normalize_scale_up_unit(row["scale_up_unit"]),
                    "file_size": int(row["file_size"] or 0),
                    "attachments": attachments,
                    "thumb_status": thumb_status,
                    "thumb_url": _thumb_url_for_row(row, "api_file_thumb", file_id=file_id) if has_thumb else "",
                    "is_3d": is_3d,
                    "is_3d_openable": is_3d_openable and not is_external_link,
                    "content_url": url_for("api_file_content", file_id=file_id),
                    "preview_model_url": url_for("api_file_preview_model", file_id=file_id)
                    if ext == ".3mf" and is_3d_openable and not is_external_link else "",
                    "download_url": url_for(
                        "api_print_ready_project_file_download",
                        project_id=project_id,
                        project_file_id=int(row["id"]),
                    ),
                    "download_name": download_name,
                    "is_external_link": is_external_link,
                    "external_url": external_url,
                    "external_source": _print_ready_external_source(row) if is_external_link else "",
                    "external_title": _print_ready_external_title(row) if is_external_link else "",
                    "external_cover_url": _print_ready_external_cover_url(row) if is_external_link else "",
                    "model_link_url": _model_link_url_from_row(row),
                    "model_link_source": _model_link_source_from_row(row),
                    "model_link_title": _model_link_title_from_row(row),
                    "printed": is_printed,
                    "printed_at": str(row["current_printed_at"] or ""),
                    "printed_by": str(row["current_printed_by"] or ""),
                }
            )
    project_files: list[dict] = []
    if getattr(current_user, "is_admin", False) and project_asset_rows is not None:
        project_files = [serialize_print_ready_project_asset_row(row) for row in project_asset_rows]
    return {
        "id": project_id,
        "owner_user_id": int(project_row["owner_user_id"] or 0),
        "owner_username": str(project_row["owner_username"] or ""),
        "title": str(project_row["title"] or ""),
        "selected_summary": str(project_row["selected_summary"] or ""),
        "status": str(project_row["status"] or "ready"),
        "created_at": str(project_row["created_at"] or ""),
        "created_at_display": format_local_datetime(project_row["created_at"]),
        "file_count": len(files) if file_rows is not None else 0,
        "printed_file_count": printed_file_count,
        "total_quantity": total_quantity,
        "files": files,
        "project_files": project_files,
        "sms_available": bool(sms_state.get("available")),
        "sms_recipient_e164": str(sms_state.get("recipient_e164") or ""),
        "sms_phone_verified": bool(sms_state.get("sms_phone_verified")),
        "zip_url": url_for("api_print_ready_zip", project_id=project_id),
        "pdf_url": url_for("api_print_ready_pdf", project_id=project_id),
    }


def get_print_ready_project_payload(project_id: int) -> tuple[Optional[dict], Optional[dict]]:
    with closing(get_conn()) as conn:
        project = conn.execute(
            "SELECT * FROM print_ready_projects WHERE id=?",
            (int(project_id),),
        ).fetchone()
        if project is None:
            return None, {"ok": False, "error": "Projektet findes ikke", "status": 404}
        if not _can_access_print_ready_project(project):
            return None, {"ok": False, "error": "Ingen adgang", "status": 403}
        files = _print_ready_file_rows(conn, int(project_id))
        if not files:
            return None, {"ok": False, "error": "Projektet indeholder ingen filer", "status": 404}
        attachment_map = _attachment_rows_for_files(conn, [int(r["file_id"]) for r in files])
        project_asset_rows = _print_ready_project_asset_rows(conn, int(project_id)) if current_user.is_admin else []
    return serialize_print_ready_project(project, files, attachment_map, project_asset_rows), None


def _load_print_ready_for_download(project_id: int) -> tuple[sqlite3.Row, list[sqlite3.Row], dict[int, list[sqlite3.Row]]]:
    with closing(get_conn()) as conn:
        project = conn.execute(
            "SELECT * FROM print_ready_projects WHERE id=?",
            (int(project_id),),
        ).fetchone()
        if project is None:
            raise FileNotFoundError("Projektet findes ikke")
        if not _can_access_print_ready_project(project):
            raise PermissionError("Ingen adgang")
        files = _print_ready_file_rows(conn, int(project_id))
        if not files:
            raise FileNotFoundError("Projektet indeholder ingen filer")
        attachment_map = _attachment_rows_for_files(conn, [int(r["file_id"]) for r in files])
    return project, files, attachment_map


def _load_pdf_font(size: int, bold: bool = False) -> Any:
    if ImageFont is None:
        return None
    env_font = os.getenv("PDF_FONT_BOLD" if bold else "PDF_FONT_REGULAR", "").strip()
    names = [
        env_font,
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/local/share/fonts/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/local/share/fonts/dejavu/DejaVuSans.ttf",
        "C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/DejaVuSans-Bold.ttf" if bold else "C:/Windows/Fonts/DejaVuSans.ttf",
    ]
    try:
        from matplotlib import font_manager

        names.append(font_manager.findfont("DejaVu Sans:style=Bold" if bold else "DejaVu Sans", fallback_to_default=False))
    except Exception:
        pass
    try:
        pil_font_dir = Path(str(ImageFont.__file__ or "")).resolve().parent
        names.append(str(pil_font_dir / ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf")))
    except Exception:
        pass
    for name in names:
        if not name:
            continue
        try:
            return ImageFont.truetype(name, size)  # type: ignore[name-defined]
        except Exception:
            continue
    try:
        return ImageFont.load_default()  # type: ignore[name-defined]
    except Exception:
        return None


def _draw_wrapped_text(draw: Any, text: str, xy: tuple[int, int], width: int, font: Any, fill: str = "#111111", line_gap: int = 4) -> int:
    x, y = xy
    value = str(text or "").strip()
    if not value:
        value = "-"

    def measure(candidate: str) -> int:
        try:
            bbox = draw.textbbox((0, 0), candidate, font=font)
            return int(bbox[2] - bbox[0])
        except Exception:
            return len(candidate) * 8

    def split_long_word(word: str) -> list[str]:
        if measure(word) <= width:
            return [word]
        chunks: list[str] = []
        current = ""
        for char in word:
            candidate = f"{current}{char}"
            if current and measure(candidate) > width:
                chunks.append(current)
                current = char
            else:
                current = candidate
        if current:
            chunks.append(current)
        return chunks or [word]

    words: list[str] = []
    for word in value.replace("\r", "").split():
        words.extend(split_long_word(word))
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        candidate_width = measure(candidate)
        if current and candidate_width > width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    if not lines:
        lines = ["-"]

    line_height = 18
    try:
        bbox = draw.textbbox((0, 0), "Ag", font=font)
        line_height = int(bbox[3] - bbox[1]) + line_gap
    except Exception:
        pass

    for line in lines[:8]:
        draw.text((x, y), line, fill=fill, font=font)
        y += line_height
    if len(lines) > 8:
        draw.text((x, y), "...", fill=fill, font=font)
        y += line_height
    return y


def _pdf_attachment_images(
    attachment_rows: list[sqlite3.Row],
    max_items: int = 3,
    max_size: tuple[int, int] = (138, 104),
) -> list[tuple[sqlite3.Row, Any]]:
    images: list[tuple[sqlite3.Row, Any]] = []
    if Image is None:
        return images
    for row in attachment_rows[:max_items]:
        try:
            path = _attachment_abs_path_from_rel(str(row["rel_name"] or ""))
            with Image.open(path) as src:
                img = ImageOps.exif_transpose(src)
                if img.mode not in {"RGB", "L"}:
                    img = img.convert("RGB")
                elif img.mode == "L":
                    img = img.convert("RGB")
                img.thumbnail(max_size)
                images.append((row, img.copy()))
        except Exception:
            continue
    return images


def _pdf_attachment_thumbnails(attachment_rows: list[sqlite3.Row], max_items: int = 3) -> list[Any]:
    return [img for _row, img in _pdf_attachment_images(attachment_rows, max_items=max_items, max_size=(138, 104))]


def _add_pdf_internal_links(
    pdf_bytes: bytes,
    links: list[dict[str, Any]],
    page_size_px: tuple[int, int],
) -> bytes:
    if not links or PdfReader is None or PdfWriter is None or PdfLink is None or PdfFit is None:
        return pdf_bytes

    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        writer = PdfWriter()
        for pdf_page in reader.pages:
            writer.add_page(pdf_page)

        page_count = len(writer.pages)
        source_w_px = max(1.0, float(page_size_px[0] or 1))
        source_h_px = max(1.0, float(page_size_px[1] or 1))
        for link in links:
            source_page = int(link.get("source_page") or 0)
            target_page = int(link.get("target_page") or 0)
            url = _clean_http_url(link.get("url", ""))
            rect_px = link.get("rect_px")
            if source_page < 0 or source_page >= page_count:
                continue
            if not url and (target_page < 0 or target_page >= page_count):
                continue
            if not isinstance(rect_px, (list, tuple)) or len(rect_px) != 4:
                continue

            page_obj = writer.pages[source_page]
            page_w_pt = float(page_obj.mediabox.width)
            page_h_pt = float(page_obj.mediabox.height)
            scale_x = page_w_pt / source_w_px
            scale_y = page_h_pt / source_h_px
            x0, y0, x1, y1 = [float(v) for v in rect_px]
            left = max(0.0, min(page_w_pt, x0 * scale_x))
            right = max(0.0, min(page_w_pt, x1 * scale_x))
            top = max(0.0, min(page_h_pt, page_h_pt - (y0 * scale_y)))
            bottom = max(0.0, min(page_h_pt, page_h_pt - (y1 * scale_y)))
            if right <= left or top <= bottom:
                continue

            writer.add_annotation(
                source_page,
                PdfLink(rect=(left, bottom, right, top), url=url)
                if url
                else PdfLink(rect=(left, bottom, right, top), target_page_index=target_page, fit=PdfFit.fit()),
            )

        out = io.BytesIO()
        writer.write(out)
        return out.getvalue()
    except Exception:
        return pdf_bytes


def build_print_ready_pdf(project: sqlite3.Row, files: list[sqlite3.Row], attachment_map: dict[int, list[sqlite3.Row]]) -> bytes:
    if Image is None or ImageDraw is None:
        raise RuntimeError("Pillow mangler, så PDF kan ikke laves")

    page_w, page_h = 1754, 1240
    pdf_resolution = 150.0
    margin = 54
    row_gap = 12
    header_h = 118
    table_header_h = 34
    col_x = [margin, 410, 690, 1050, 1140]
    col_w = [340, 260, 340, 70, page_w - margin - 1140]
    font_title = _load_pdf_font(30, bold=True)
    font_meta = _load_pdf_font(17)
    font_head = _load_pdf_font(16, bold=True)
    font_body = _load_pdf_font(15)
    created_label = format_local_datetime(project["created_at"])

    pages: list[Any] = []
    summary_links: list[dict[str, Any]] = []
    page = Image.new("RGB", (page_w, page_h), "white")
    draw = ImageDraw.Draw(page)

    def add_header(page_no: int) -> int:
        nonlocal draw
        draw.rectangle((0, 0, page_w, page_h), fill="white")
        draw.text((margin, 34), "Produktionsinfo - Klar til print", fill="#111111", font=font_title)
        draw.text((margin, 76), f"Bruger: {project['owner_username']}  |  Projekt: {project['title']}", fill="#333333", font=font_meta)
        draw.text((margin, 102), f"Oprettet: {created_label}  |  Side {page_no}", fill="#555555", font=font_meta)
        y0 = header_h + 10
        draw.rectangle((margin, y0, page_w - margin, y0 + table_header_h), fill="#e9eef5", outline="#c8d1dc")
        headers = ["Sti i mappe", "Filnavn", "Info", "Antal", "Vedhæftede billeder"]
        for x, title in zip(col_x, headers):
            draw.text((x + 8, y0 + 8), title, fill="#111111", font=font_head)
        return y0 + table_header_h + row_gap

    y = add_header(1)
    page_no = 1
    for row in files:
        file_id = int(row["file_id"])
        display_path = _print_ready_display_path(project, row)
        display_name = _print_ready_display_name(row)
        link_url = _print_ready_external_url(row)
        info_text = print_info_with_scale(row)
        attachments = attachment_map.get(file_id, [])
        thumbs = _pdf_attachment_images(attachments, max_items=3, max_size=(138, 104))
        text_probe = Image.new("RGB", (10, 10), "white")
        probe_draw = ImageDraw.Draw(text_probe)
        text_heights = [
            _draw_wrapped_text(probe_draw, display_path, (0, 0), col_w[0] - 16, font_body),
            _draw_wrapped_text(probe_draw, display_name, (0, 0), col_w[1] - 16, font_body),
            _draw_wrapped_text(probe_draw, info_text, (0, 0), col_w[2] - 16, font_body),
        ]
        thumb_h = 118 if thumbs or attachments else 24
        row_h = max(80, max(text_heights) + 18, thumb_h + 18)
        if y + row_h > page_h - margin:
            pages.append(page)
            page_no += 1
            page = Image.new("RGB", (page_w, page_h), "white")
            draw = ImageDraw.Draw(page)
            y = add_header(page_no)

        draw.rectangle((margin, y, page_w - margin, y + row_h), fill="#ffffff", outline="#d8dee7")
        for x in col_x[1:]:
            draw.line((x, y, x, y + row_h), fill="#d8dee7", width=1)
        _draw_wrapped_text(draw, display_path, (col_x[0] + 8, y + 10), col_w[0] - 16, font_body)
        _draw_wrapped_text(
            draw,
            display_name,
            (col_x[1] + 8, y + 10),
            col_w[1] - 16,
            font_body,
            fill="#0f5dbd" if link_url else "#111111",
        )
        _draw_wrapped_text(draw, info_text, (col_x[2] + 8, y + 10), col_w[2] - 16, font_body)
        draw.text((col_x[3] + 22, y + 10), str(max(1, int(row["quantity"] or 1))), fill="#111111", font=font_body)
        if link_url:
            summary_links.append(
                {
                    "source_page": len(pages),
                    "url": link_url,
                    "rect_px": (col_x[1] + 4, y + 4, col_x[2] - 4, y + row_h - 4),
                }
            )

        img_x = col_x[4] + 8
        img_y = y + 8
        if thumbs:
            source_page_index = len(pages)
            for attachment_row, thumb in thumbs:
                draw.rectangle((img_x - 1, img_y - 1, img_x + thumb.width + 1, img_y + thumb.height + 1), outline="#c8d1dc")
                page.paste(thumb, (img_x, img_y))
                try:
                    summary_links.append(
                        {
                            "source_page": source_page_index,
                            "attachment_id": int(attachment_row["id"]),
                            "rect_px": (img_x - 3, img_y - 3, img_x + thumb.width + 3, img_y + thumb.height + 3),
                        }
                    )
                except Exception:
                    pass
                img_x += 152
        else:
            draw.text((img_x, img_y + 4), "Ingen billeder", fill="#666666", font=font_body)
        if len(attachments) > len(thumbs):
            draw.text((img_x, img_y + 22), f"+{len(attachments) - len(thumbs)} flere", fill="#666666", font=font_body)
        y += row_h + row_gap

    pages.append(page)

    appendix_no = 0
    attachment_target_pages: dict[int, int] = {}
    for row in files:
        file_id = int(row["file_id"])
        display_path = _print_ready_display_path(project, row)
        display_name = _print_ready_display_name(row)
        attachment_rows = attachment_map.get(file_id, [])
        for attachment_row, image in _pdf_attachment_images(attachment_rows, max_items=1000, max_size=(page_w - (margin * 2), page_h - 260)):
            appendix_no += 1
            page_no += 1
            attachment_page = Image.new("RGB", (page_w, page_h), "white")
            attachment_draw = ImageDraw.Draw(attachment_page)
            try:
                attachment_target_pages[int(attachment_row["id"])] = len(pages)
            except Exception:
                pass
            attachment_draw.text((margin, 40), f"Bilag {appendix_no} - Vedhæftet billede", fill="#111111", font=font_title)
            attachment_draw.text((margin, 82), f"Fil: {display_name}", fill="#333333", font=font_meta)
            attachment_draw.text((margin, 108), f"Sti: {display_path}", fill="#333333", font=font_meta)
            attachment_draw.text(
                (margin, 134),
                f"Billede: {attachment_row['original_name'] or attachment_row['rel_name']}  |  Side {page_no}",
                fill="#555555",
                font=font_meta,
            )

            img_x = max(margin, int((page_w - image.width) / 2))
            img_y = 178
            attachment_draw.rectangle(
                (img_x - 2, img_y - 2, img_x + image.width + 2, img_y + image.height + 2),
                outline="#c8d1dc",
                width=2,
            )
            attachment_page.paste(image, (img_x, img_y))
            pages.append(attachment_page)

    out = io.BytesIO()
    pages[0].save(out, format="PDF", save_all=True, append_images=pages[1:], resolution=pdf_resolution)
    pdf_bytes = out.getvalue()
    resolved_links = []
    for link in summary_links:
        url = _clean_http_url(link.get("url", ""))
        if url:
            resolved_links.append(
                {
                    "source_page": int(link.get("source_page") or 0),
                    "url": url,
                    "rect_px": link.get("rect_px"),
                }
            )
            continue
        target_page = attachment_target_pages.get(int(link.get("attachment_id") or 0))
        if target_page is None:
            continue
        resolved_links.append(
            {
                "source_page": int(link.get("source_page") or 0),
                "target_page": int(target_page),
                "rect_px": link.get("rect_px"),
            }
        )
    return _add_pdf_internal_links(pdf_bytes, resolved_links, (page_w, page_h))


def build_print_ready_zip(project: sqlite3.Row, files: list[sqlite3.Row], attachment_map: dict[int, list[sqlite3.Row]]) -> bytes:
    out = io.BytesIO()
    pdf_bytes = build_print_ready_pdf(project, files, attachment_map)
    used_names: set[str] = set()
    link_summary_lines: list[str] = []

    def unique_name(name: str) -> str:
        base = name
        stem = str(Path(base).with_suffix(""))
        suffix = Path(base).suffix
        idx = 1
        while base in used_names:
            idx += 1
            base = f"{stem}_{idx}{suffix}"
        used_names.add(base)
        return base

    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("produktions-info.pdf", pdf_bytes)
        for row in files:
            display_folder = _print_ready_display_path(project, row)
            if display_folder == ".":
                display_folder = ""
            link_url = _print_ready_external_url(row)
            display_name = _print_ready_display_name(row)
            download_name = _print_ready_download_filename(row)
            file_arc = unique_name(
                _safe_zip_arcname(
                    "filer",
                    display_folder,
                    download_name,
                )
            )
            wrote_file = False
            try:
                path = file_disk_path(row)
                if path.exists() and path.is_file():
                    zf.write(path, file_arc)
                    wrote_file = True
            except Exception:
                pass

            if link_url:
                if not wrote_file:
                    zf.writestr(file_arc, f"[InternetShortcut]\nURL={link_url}\n")
                source = _print_ready_external_source(row)
                link_summary_lines.extend(
                    [
                        f"Navn: {display_name}",
                        f"Sti: {display_folder or '.'}",
                        f"Kilde: {source or '-'}",
                        f"URL: {link_url}",
                        "",
                    ]
                )
            model_link_url = _model_link_url_from_row(row)
            if model_link_url:
                model_source = _model_link_source_from_row(row)
                model_title = _model_link_title_from_row(row)
                link_summary_lines.extend(
                    [
                        f"Fil: {display_name}",
                        f"Sti: {display_folder or '.'}",
                        f"Model-link: {model_title or model_source or '-'}",
                        f"Kilde: {model_source or '-'}",
                        f"URL: {model_link_url}",
                        "",
                    ]
                )

            file_label = _safe_zip_arcname(display_folder, Path(str(row["filename"] or "fil")).stem or "fil")
            for attachment in attachment_map.get(int(row["file_id"]), []):
                try:
                    attachment_path = _attachment_abs_path_from_rel(str(attachment["rel_name"] or ""))
                    if not attachment_path.exists() or not attachment_path.is_file():
                        continue
                    attachment_arc = unique_name(
                        _safe_zip_arcname(
                            "billeder",
                            file_label,
                            str(attachment["original_name"] or attachment_path.name),
                        )
                    )
                    zf.write(attachment_path, attachment_arc)
                except Exception:
                    continue
        if link_summary_lines:
            zf.writestr(unique_name(_safe_zip_arcname("links", "links.txt")), "\n".join(link_summary_lines).rstrip() + "\n")
    return out.getvalue()


def tus_headers(extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    headers: Dict[str, str] = {
        "Tus-Resumable": "1.0.0",
        "Tus-Version": "1.0.0",
        "Tus-Extension": "creation",
    }
    if extra:
        headers.update(extra)
    return headers


def tus_require_version() -> Optional[Tuple[dict, int]]:
    ver = str(request.headers.get("Tus-Resumable") or "").strip()
    if ver != "1.0.0":
        return ({"ok": False, "error": "Missing or invalid Tus-Resumable"}, 412)
    return None


def parse_tus_metadata(raw: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not raw:
        return out
    for pair in raw.split(","):
        part = str(pair or "").strip()
        if not part:
            continue
        chunks = part.split(" ", 1)
        if len(chunks) != 2:
            continue
        key = chunks[0].strip()
        if not key:
            continue
        encoded = chunks[1].strip()
        try:
            decoded = base64.b64decode(encoded).decode("utf-8") if encoded else ""
        except Exception:
            decoded = ""
        out[key] = decoded
    return out


def tus_upload_paths(upload_id: str) -> Tuple[Path, Path]:
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(upload_id or ""))
    if not safe_id:
        raise ValueError("Invalid upload id")
    return (TUS_TMP_DIR / f"{safe_id}.bin", TUS_TMP_DIR / f"{safe_id}.json")


def tus_load_meta(upload_id: str) -> Optional[Dict[str, Any]]:
    try:
        _, meta_path = tus_upload_paths(upload_id)
        if not meta_path.exists():
            return None
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return None


def tus_store_meta(upload_id: str, meta: Dict[str, Any]) -> None:
    _, meta_path = tus_upload_paths(upload_id)
    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


def share_folder_allowed(folder_path: str, allowed_folders: list[str]) -> bool:
    folder = normalize_folder_path(folder_path)
    if not folder:
        return False
    for base in allowed_folders:
        b = normalize_folder_path(base)
        if folder == b or folder.startswith(b + "/"):
            return True
    return False


MAKERWORLD_DESIGN_API = "https://api.bambulab.com/v1/design-service/design/{design_id}?trafficSource=browse&visitHistory=false"
MAKERWORLD_INSTANCE_DOWNLOAD_API = "https://makerworld.com/api/v1/design-service/instance/{instance_id}/f3mf?type=download&fileType="
MAKERWORLD_INSTANCE_FILE_API = "https://makerworld.com/api/v1/design-service/instance/{instance_id}/f3mf"
MAKERWORLD_BAMBU_SIGNIN_PAGE_URL = "https://bambulab.com/en/sign-in"
MAKERWORLD_BAMBU_SIGNIN_API_URL = "https://bambulab.com/api/sign-in/form"
PRINTABLES_GRAPHQL_API = "https://api.printables.com/graphql/"
PRINTABLES_MEDIA_BASE_URL = "https://media.printables.com/"
MAKERWORLD_HTTP_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)
MAKERWORLD_LICENSE_LABELS = {
    "BY": "Creative Commons Attribution",
    "BY-SA": "Creative Commons Attribution-ShareAlike",
    "BY-ND": "Creative Commons Attribution-NoDerivatives",
    "BY-NC": "Creative Commons Attribution-NonCommercial",
    "BY-NC-SA": "Creative Commons Attribution-NonCommercial-ShareAlike",
    "BY-NC-ND": "Creative Commons Attribution-NonCommercial-NoDerivatives",
    "CC0": "Public Domain",
    "PUBLIC_DOMAIN": "Public Domain",
}
PRINTABLES_PREVIEW_QUERY = """
query Fjord3DPrintablesPreview($id: ID!) {
  print(id: $id) {
    id
    name
    slug
    summary
    description
    downloadCount
    likesCount
    makesCount
    commentCount
    ratingAvg
    ratingCount
    displayCount
    filesCount
    imagesCount
    user { publicUsername handle }
    category { name }
    license { abbreviation name }
    tags { name }
    image { name filePreview filePath filePreviewPath }
    images { name filePreview filePath filePreviewPath order }
    stls { id name folder fileSize filePreviewPath }
    gcodes { id name folder fileSize printDuration layerHeight weight nozzleDiameter filePreviewPath }
    otherFiles { id name folder fileSize filePreviewPath fileFormat }
  }
}
"""


def _makerworld_ids_from_url(raw_url: str) -> tuple[int, Optional[int]]:
    parsed = urllib_parse.urlparse(str(raw_url or "").strip())
    host = parsed.netloc.lower().split(":")[0]
    if host not in {"makerworld.com", "www.makerworld.com"}:
        raise ValueError("Indsæt et MakerWorld-link.")
    match = re.search(r"/models/(\d+)", parsed.path or "")
    if not match:
        raise ValueError("Kunne ikke finde MakerWorld model-id i linket.")
    profile_match = re.search(r"profileId-(\d+)", parsed.fragment or "", re.IGNORECASE)
    return int(match.group(1)), int(profile_match.group(1)) if profile_match else None


def _makerworld_fetch_design(design_id: int) -> dict[str, Any]:
    api_url = MAKERWORLD_DESIGN_API.format(design_id=int(design_id))
    req = urllib_request.Request(
        api_url,
        headers={
            "Accept": "application/json",
            "User-Agent": "Fjord3D/1.0 (+https://fjord3d.local)",
        },
    )
    try:
        with urllib_request.urlopen(req, timeout=20) as resp:
            raw = resp.read(4_000_000)
    except urllib_error.HTTPError as exc:
        if int(exc.code or 0) == 404:
            raise ValueError("MakerWorld-modellen blev ikke fundet.") from exc
        raise ValueError(f"MakerWorld svarede med HTTP {int(exc.code or 0)}.") from exc
    except urllib_error.URLError as exc:
        raise ValueError("Kunne ikke kontakte MakerWorld lige nu.") from exc
    except Exception as exc:
        raise ValueError("Kunne ikke hente MakerWorld-oplysninger.") from exc

    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ValueError("MakerWorld sendte et ugyldigt svar.") from exc
    if not isinstance(data, dict) or not data.get("id"):
        raise ValueError("MakerWorld-linket gav ikke en gyldig model.")
    return data


def _int_from_any(value: Any, default: int = 0) -> int:
    try:
        if value is None or value == "":
            return int(default)
        return int(float(str(value).strip()))
    except Exception:
        return int(default)


def _makerworld_image_url(value: Any) -> str:
    if isinstance(value, dict):
        return str(value.get("url") or "").strip()
    return str(value or "").strip()


def _makerworld_model_file_summary(item: dict[str, Any], index: int, folder_hint: str = "") -> dict[str, Any]:
    model_name = str(item.get("modelName") or item.get("modelFileName") or item.get("name") or "").strip()
    if not model_name:
        model_name = f"Fil {index + 1}"

    suffix = str(Path(model_name).suffix or "").strip().lstrip(".").lower()
    model_type = str(item.get("modelType") or "").strip().lower() or suffix
    file_type = str(model_type or suffix or "fil").upper()

    settings = item.get("projectSettings") if isinstance(item.get("projectSettings"), dict) else {}
    folder = str(item.get("dirName") or folder_hint or "").strip()
    cover_url = str(item.get("thumbnailUrl") or _makerworld_image_url(item.get("thumbnail")) or "").strip()

    return {
        "id": str(item.get("unikey") or item.get("id") or f"makerworld-file-{index}").strip(),
        "title": model_name,
        "cover_url": cover_url,
        "picture_urls": _unique_strings([cover_url], limit=1),
        "file_type": file_type,
        "file_size": _int_from_any(item.get("modelSize") or item.get("size")),
        "folder": folder,
        "print_time_seconds": 0,
        "weight_g": 0,
        "settings": {
            "layer_height": str(settings.get("layerHeight") or "").strip(),
            "nozzle": str(settings.get("nozzle") or "").strip(),
            "wall_loops": str(settings.get("wallLoops") or "").strip(),
            "infill": str(settings.get("sparseInfillDensity") or "").strip(),
        },
        "compatible_printers": [],
    }


def _makerworld_collect_model_files(raw_items: Any, limit: int = 60) -> list[dict[str, Any]]:
    files_out: list[dict[str, Any]] = []

    def walk(items: Any, folder_prefix: str = "") -> None:
        if len(files_out) >= limit or not isinstance(items, list):
            return
        for item in items:
            if len(files_out) >= limit:
                return
            if not isinstance(item, dict):
                continue

            dir_name = str(item.get("dirName") or "").strip()
            current_folder = folder_prefix
            if dir_name:
                current_folder = f"{folder_prefix}/{dir_name}" if folder_prefix else dir_name

            children = item.get("children") if isinstance(item.get("children"), list) else []
            is_dir = bool(item.get("isDir")) or (children and not str(item.get("modelName") or "").strip())
            if is_dir:
                walk(children, current_folder)
                continue

            files_out.append(_makerworld_model_file_summary(item, len(files_out), folder_hint=current_folder))
            if children:
                walk(children, current_folder)

    walk(raw_items)
    return files_out


def _makerworld_profile_summary(
    instance: dict[str, Any],
    selected_profile_hint: Optional[int],
    design_creator_uid: Any = None,
) -> dict[str, Any]:
    ext = instance.get("extention") if isinstance(instance.get("extention"), dict) else {}
    model_info = ext.get("modelInfo") if isinstance(ext.get("modelInfo"), dict) else {}
    settings = model_info.get("projectSettings") if isinstance(model_info.get("projectSettings"), dict) else {}
    plates = model_info.get("plates") if isinstance(model_info.get("plates"), list) else []
    compatibility = model_info.get("compatibility") if isinstance(model_info.get("compatibility"), dict) else {}
    other_compat = model_info.get("otherCompatibility") if isinstance(model_info.get("otherCompatibility"), list) else []
    creator = instance.get("instanceCreator") if isinstance(instance.get("instanceCreator"), dict) else {}
    pictures = instance.get("pictures") if isinstance(instance.get("pictures"), list) else []
    filaments = instance.get("instanceFilaments") if isinstance(instance.get("instanceFilaments"), list) else []
    rating_count = int(instance.get("ratingCount") or 0)
    rating_total = float(instance.get("ratingScoreTotal") or 0)
    profile_instance_id = int(instance.get("id") or 0)
    profile_id = int(instance.get("profileId") or 0)
    creator_uid = str(creator.get("uid") or "").strip()

    printer_names = []
    for item in [compatibility, *[x for x in other_compat if isinstance(x, dict)]]:
        name = str(item.get("devProductName") or item.get("devModelName") or "").strip()
        nozzle = item.get("nozzleDiameter")
        if name and nozzle:
            name = f"{name} {nozzle}mm"
        if name:
            printer_names.append(name)

    plate_images = []
    for plate in plates[:6]:
        if not isinstance(plate, dict):
            continue
        plate_images.extend(
            [
                _makerworld_image_url(plate.get("thumbnail")),
                _makerworld_image_url(plate.get("top_picture")),
                _makerworld_image_url(plate.get("pick_picture")),
            ]
        )

    return {
        "id": profile_instance_id,
        "profile_id": profile_id,
        "download_url": MAKERWORLD_INSTANCE_DOWNLOAD_API.format(instance_id=profile_instance_id),
        "title": str(instance.get("title") or instance.get("titleTranslated") or "Printprofil").strip(),
        "creator": str(creator.get("name") or creator.get("handle") or "").strip(),
        "cover_url": _makerworld_image_url(instance.get("cover")),
        "picture_urls": _unique_strings([*[_makerworld_image_url(p) for p in pictures], *plate_images], limit=8),
        "is_default": bool(instance.get("isDefault")),
        "is_designer": bool(creator_uid and creator_uid == str(design_creator_uid or "").strip()),
        "selected": bool(selected_profile_hint and selected_profile_hint in {profile_instance_id, profile_id}),
        "print_time_seconds": int(instance.get("prediction") or 0),
        "plate_count": len(plates),
        "weight_g": int(instance.get("weight") or 0),
        "download_count": int(instance.get("downloadCount") or 0),
        "print_count": int(instance.get("printCount") or 0),
        "rating": round(rating_total / rating_count, 1) if rating_count > 0 else None,
        "rating_count": rating_count,
        "need_ams": bool(instance.get("needAms")),
        "material_count": int(instance.get("materialCnt") or 0),
        "filaments": [
            {
                "type": str(item.get("type") or "").strip(),
                "color": str(item.get("color") or "").strip(),
                "used_g": str(item.get("usedG") or "").strip(),
            }
            for item in filaments[:6]
            if isinstance(item, dict)
        ],
        "settings": {
            "layer_height": str(settings.get("layerHeight") or "").strip(),
            "wall_loops": str(settings.get("wallLoops") or "").strip(),
            "infill": str(settings.get("sparseInfillDensity") or "").strip(),
        },
        "compatible_printers": _unique_strings(printer_names, limit=12),
    }


def makerworld_preview_from_url(raw_url: str) -> dict[str, Any]:
    design_id, selected_profile_hint = _makerworld_ids_from_url(raw_url)
    data = _makerworld_fetch_design(design_id)
    creator = data.get("designCreator") if isinstance(data.get("designCreator"), dict) else {}
    extension = data.get("designExtension") if isinstance(data.get("designExtension"), dict) else {}
    design_pictures = extension.get("design_pictures") if isinstance(extension.get("design_pictures"), list) else []
    model_files = _makerworld_collect_model_files(extension.get("model_files"), limit=80)
    license_code = str(data.get("license") or "").strip()
    profiles = [
        _makerworld_profile_summary(instance, selected_profile_hint, creator.get("uid"))
        for instance in (data.get("instances") if isinstance(data.get("instances"), list) else [])
        if isinstance(instance, dict)
    ]
    if profiles and not any(p.get("selected") for p in profiles):
        default_id = int(data.get("defaultInstanceId") or 0)
        for profile in profiles:
            if int(profile.get("id") or 0) == default_id:
                profile["selected"] = True
                break
        if not any(p.get("selected") for p in profiles):
            profiles[0]["selected"] = True

    image_urls = _unique_strings(
        [
            data.get("coverUrl"),
            data.get("coverPortrait"),
            data.get("coverLandscape"),
            *[_makerworld_image_url(item) for item in design_pictures],
            *[profile.get("cover_url") for profile in profiles],
        ],
        limit=12,
    )
    categories = []
    for category in data.get("categories") if isinstance(data.get("categories"), list) else []:
        if isinstance(category, dict):
            name = str(category.get("name") or category.get("title") or "").strip()
            if name:
                categories.append(name)

    return {
        "source": "makerworld",
        "source_label": "MakerWorld",
        "url": str(raw_url or "").strip(),
        "design_id": int(data.get("id") or design_id),
        "model_id": str(data.get("modelId") or "").strip(),
        "title": str(data.get("title") or data.get("titleTranslated") or "MakerWorld model").strip(),
        "creator": str(creator.get("name") or creator.get("handle") or "").strip(),
        "creator_handle": str(creator.get("handle") or "").strip(),
        "cover_url": image_urls[0] if image_urls else "",
        "image_urls": image_urls,
        "description": _plain_text_from_html(data.get("summary") or data.get("summaryTranslated") or ""),
        "license": {
            "code": license_code,
            "label": MAKERWORLD_LICENSE_LABELS.get(license_code, license_code or "Ukendt licens"),
        },
        "stats": {
            "likes": int(data.get("likeCount") or 0),
            "downloads": int(data.get("downloadCount") or 0),
            "prints": int(data.get("printCount") or 0),
            "comments": int(data.get("commentCount") or 0),
            "collections": int(data.get("collectionCount") or 0),
        },
        "categories": _unique_strings(categories, limit=6),
        "profiles": profiles,
        "profiles_count": len(profiles),
        "profiles_overview_label": "Profiler fundet",
        "profiles_section_title": "Printprofiler på linket",
        "profiles_empty_text": "Ingen printprofiler fundet på linket.",
        "files": model_files,
        "files_count": len(model_files),
        "files_overview_label": "STL/CAD filer",
        "files_section_title": "STL/CAD filer på linket",
        "files_empty_text": "Ingen STL/CAD filer fundet på linket.",
    }


def _printables_id_from_url(raw_url: str) -> int:
    parsed = urllib_parse.urlparse(str(raw_url or "").strip())
    host = parsed.netloc.lower().split(":")[0]
    if host not in {"printables.com", "www.printables.com"}:
        raise ValueError("Indsæt et Printables-link.")

    match = re.search(r"/(?:[a-z]{2}/)?model/(\d+)(?:-|/|$)", parsed.path or "", re.IGNORECASE)
    if not match:
        raise ValueError("Kunne ikke finde Printables model-id i linket.")
    return int(match.group(1))


def _printables_graphql_request(query: str, variables: dict[str, Any]) -> dict[str, Any]:
    payload = json.dumps(
        {
            "query": str(query or ""),
            "variables": variables if isinstance(variables, dict) else {},
        },
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib_request.Request(
        PRINTABLES_GRAPHQL_API,
        data=payload,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": MAKERWORLD_HTTP_USER_AGENT,
        },
        method="POST",
    )
    try:
        with urllib_request.urlopen(req, timeout=20) as resp:
            raw = resp.read(6_000_000)
    except urllib_error.HTTPError as exc:
        raise ValueError(f"Printables svarede med HTTP {int(exc.code or 0)}.") from exc
    except urllib_error.URLError as exc:
        raise ValueError("Kunne ikke kontakte Printables lige nu.") from exc
    except Exception as exc:
        raise ValueError("Kunne ikke hente Printables-oplysninger.") from exc

    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ValueError("Printables sendte et ugyldigt svar.") from exc
    if not isinstance(data, dict):
        raise ValueError("Printables sendte et ugyldigt svar.")
    errors = data.get("errors")
    if isinstance(errors, list) and errors:
        first_error = errors[0] if isinstance(errors[0], dict) else {}
        message = str(first_error.get("message") or "").strip() if isinstance(first_error, dict) else ""
        raise ValueError(message or "Printables returnerede en fejl.")
    return data


def _printables_media_url(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    raw = raw.split("#", 1)[0].strip()
    parsed = urllib_parse.urlparse(raw)
    if parsed.scheme.lower() in {"http", "https"} and parsed.netloc:
        return raw
    raw = raw.lstrip("/")
    if not raw:
        return ""
    return urllib_parse.urljoin(PRINTABLES_MEDIA_BASE_URL, raw)


def _printables_image_from_item(item: Any) -> str:
    if not isinstance(item, dict):
        return ""
    return _printables_media_url(item.get("filePreviewPath") or item.get("filePreview") or item.get("filePath"))


def _printables_file_profile(item: dict[str, Any], kind: str, index: int) -> dict[str, Any]:
    name = str(item.get("name") or f"Fil {index + 1}").strip() or f"Fil {index + 1}"
    folder = str(item.get("folder") or "").strip()
    suffix = Path(name).suffix.replace(".", "").upper()
    file_type = str(kind or suffix or "Fil").strip()
    settings: dict[str, str] = {}
    layer_height = str(item.get("layerHeight") or "").strip()
    nozzle = str(item.get("nozzleDiameter") or "").strip()
    if layer_height:
        settings["layer_height"] = layer_height
    if nozzle:
        settings["nozzle"] = f"{nozzle}mm dyse"

    return {
        "id": str(item.get("id") or f"{kind}-{index}"),
        "title": name,
        "cover_url": _printables_media_url(item.get("filePreviewPath")),
        "picture_urls": _unique_strings([_printables_media_url(item.get("filePreviewPath"))], limit=1),
        "file_type": file_type.upper(),
        "file_size": _int_from_any(item.get("fileSize")),
        "folder": folder,
        "print_time_seconds": _int_from_any(item.get("printDuration")),
        "weight_g": _int_from_any(item.get("weight")),
        "settings": settings,
        "compatible_printers": _unique_strings([folder], limit=1),
    }


def printables_preview_from_url(raw_url: str) -> dict[str, Any]:
    print_id = _printables_id_from_url(raw_url)
    response = _printables_graphql_request(PRINTABLES_PREVIEW_QUERY, {"id": str(print_id)})
    data_root = response.get("data") if isinstance(response.get("data"), dict) else {}
    data = data_root.get("print") if isinstance(data_root, dict) else None
    if not isinstance(data, dict) or not data.get("id"):
        raise ValueError("Printables-modellen blev ikke fundet.")

    user = data.get("user") if isinstance(data.get("user"), dict) else {}
    category = data.get("category") if isinstance(data.get("category"), dict) else {}
    license_data = data.get("license") if isinstance(data.get("license"), dict) else {}
    images = data.get("images") if isinstance(data.get("images"), list) else []
    image_urls = _unique_strings(
        [
            _printables_image_from_item(data.get("image")),
            *[_printables_image_from_item(item) for item in sorted(
                [item for item in images if isinstance(item, dict)],
                key=lambda item: _int_from_any(item.get("order"), 999),
            )],
        ],
        limit=12,
    )

    file_profiles: list[dict[str, Any]] = []
    for kind, items in (
        ("STL", data.get("stls") if isinstance(data.get("stls"), list) else []),
        ("GCODE", data.get("gcodes") if isinstance(data.get("gcodes"), list) else []),
        ("FIL", data.get("otherFiles") if isinstance(data.get("otherFiles"), list) else []),
    ):
        for item in items:
            if not isinstance(item, dict):
                continue
            file_profiles.append(_printables_file_profile(item, kind, len(file_profiles)))
            if len(file_profiles) >= 12:
                break
        if len(file_profiles) >= 12:
            break

    tag_names = [
        str(tag.get("name") or "").strip()
        for tag in (data.get("tags") if isinstance(data.get("tags"), list) else [])
        if isinstance(tag, dict)
    ]
    category_name = str(category.get("name") or "").strip()
    creator = str(user.get("publicUsername") or user.get("handle") or "").strip()
    license_code = str(license_data.get("abbreviation") or "").strip()
    license_label = str(license_data.get("name") or license_code or "").strip()
    title = str(data.get("name") or "Printables model").strip() or "Printables model"
    slug = str(data.get("slug") or "").strip()

    return {
        "source": "printables",
        "source_label": "Printables",
        "url": str(raw_url or "").strip(),
        "design_id": int(data.get("id") or print_id),
        "model_id": str(data.get("id") or print_id),
        "slug": slug,
        "title": title,
        "creator": creator,
        "creator_handle": str(user.get("handle") or "").strip(),
        "cover_url": image_urls[0] if image_urls else "",
        "image_urls": image_urls,
        "description": _plain_text_from_html(data.get("description") or data.get("summary") or ""),
        "license": {
            "code": license_code,
            "label": license_label or "Ukendt licens",
        },
        "stats": {
            "likes": _int_from_any(data.get("likesCount")),
            "downloads": _int_from_any(data.get("downloadCount")),
            "prints": _int_from_any(data.get("makesCount")),
            "comments": _int_from_any(data.get("commentCount")),
            "views": _int_from_any(data.get("displayCount")),
            "files": _int_from_any(data.get("filesCount")),
        },
        "categories": _unique_strings([category_name, *tag_names], limit=6),
        "files": file_profiles,
        "files_count": _int_from_any(data.get("filesCount"), len(file_profiles)),
        "files_overview_label": "Filer fundet",
        "files_section_title": "Filer på linket",
        "files_empty_text": "Ingen filer fundet på linket.",
        "profiles": file_profiles,
        "profiles_count": _int_from_any(data.get("filesCount"), len(file_profiles)),
        "profiles_overview_label": "Filer fundet",
        "profiles_section_title": "Filer på linket",
        "profiles_empty_text": "Ingen filer fundet på linket.",
    }


def external_link_preview_from_url(raw_url: str) -> dict[str, Any]:
    parsed = urllib_parse.urlparse(str(raw_url or "").strip())
    host = parsed.netloc.lower().split(":")[0]
    if host in {"makerworld.com", "www.makerworld.com"}:
        return makerworld_preview_from_url(raw_url)
    if host in {"printables.com", "www.printables.com"}:
        return printables_preview_from_url(raw_url)
    raise ValueError("Denne link-kilde er ikke understøttet endnu.")


def generic_external_link_preview_from_url(raw_url: str) -> dict[str, Any]:
    clean_url = _clean_http_url(raw_url)
    parsed = urllib_parse.urlparse(clean_url)
    host = re.sub(r"^www\.", "", parsed.netloc.lower().split(":")[0])
    path_name = urllib_parse.unquote(Path(parsed.path or "").stem).replace("-", " ").replace("_", " ").strip()
    title = re.sub(r"\s+", " ", path_name).strip().title() if path_name else ""
    return {
        "source": "link",
        "source_label": host or "Link",
        "url": clean_url,
        "title": title or host or "Model link",
        "creator": "",
        "creator_handle": "",
        "cover_url": "",
        "image_urls": [],
        "description": "",
        "license": {"code": "", "label": ""},
        "stats": {},
        "categories": [],
        "files": [],
        "files_count": 0,
        "files_overview_label": "Filer fundet",
        "files_section_title": "Filer på linket",
        "files_empty_text": "Ingen filer fundet på linket.",
        "profiles": [],
        "profiles_count": 0,
        "profiles_overview_label": "Profiler fundet",
        "profiles_section_title": "Printprofiler på linket",
        "profiles_empty_text": "Ingen printprofiler fundet på linket.",
    }


def _makerworld_cloudflare_blocked(payload_text: str) -> bool:
    text = str(payload_text or "").strip().lower()
    if not text:
        return False
    return "just a moment" in text and "cloudflare" in text


def _makerworld_json_request(
    url: str,
    opener: Optional[Any] = None,
    method: str = "GET",
    json_payload: Optional[dict[str, Any]] = None,
    headers: Optional[dict[str, str]] = None,
    timeout: int = 15,
) -> dict[str, Any]:
    req_headers: dict[str, str] = {
        "Accept": "application/json, text/plain, */*",
        "User-Agent": MAKERWORLD_HTTP_USER_AGENT,
    }
    if headers:
        req_headers.update(headers)

    data_bytes: Optional[bytes] = None
    if json_payload is not None:
        req_headers["Content-Type"] = "application/json"
        data_bytes = json.dumps(json_payload, ensure_ascii=False).encode("utf-8")

    method_upper = str(method or "GET").upper()

    if opener is not None and hasattr(opener, "request") and not hasattr(opener, "open"):
        try:
            response = opener.request(
                method_upper,
                url,
                headers=req_headers,
                json=json_payload if json_payload is not None else None,
                timeout=timeout,
            )
        except Exception as exc:
            raise ValueError("Kunne ikke kontakte MakerWorld/Bambu fra serveren.") from exc

        status_code = int(getattr(response, "status_code", 0) or 0)
        content_type = str(getattr(response, "headers", {}).get("content-type") or "").lower()
        text = str(getattr(response, "text", "") or "")

        if "text/html" in content_type and _makerworld_cloudflare_blocked(text):
            raise ValueError("MakerWorld login blev blokeret af Cloudflare challenge på serveren.")

        if status_code >= 400:
            if status_code == 403 and _makerworld_cloudflare_blocked(text):
                raise ValueError("MakerWorld login blev blokeret af Cloudflare challenge på serveren.")

            err = ""
            if text:
                try:
                    body_data = json.loads(text)
                    if isinstance(body_data, dict):
                        err = str(body_data.get("error") or body_data.get("message") or "").strip()
                except Exception:
                    err = ""
            if not err:
                err = f"MakerWorld/Bambu svarede med HTTP {status_code}."
            raise ValueError(err)

        if not text:
            return {}

        try:
            data = json.loads(text)
        except Exception as exc:
            raise ValueError("Ugyldigt svar fra MakerWorld/Bambu API.") from exc

        if not isinstance(data, dict):
            raise ValueError("Ugyldigt svar fra MakerWorld/Bambu API.")

        code = data.get("code")
        if code not in (None, 0):
            err = str(data.get("error") or data.get("message") or "").strip()
            raise ValueError(err or "MakerWorld/Bambu returnerede en fejl.")

        return data

    req = urllib_request.Request(url, data=data_bytes, headers=req_headers, method=method_upper)
    open_fn = opener.open if opener is not None else urllib_request.urlopen

    try:
        with open_fn(req, timeout=timeout) as resp:
            raw = resp.read(2_000_000)
            text = raw.decode("utf-8", "ignore")
            content_type = str(resp.headers.get("content-type") or "").lower()
            if "text/html" in content_type and _makerworld_cloudflare_blocked(text):
                raise ValueError("MakerWorld login blev blokeret af Cloudflare challenge på serveren.")

            if not text:
                return {}

            try:
                data = json.loads(text)
            except Exception as exc:
                raise ValueError("Ugyldigt svar fra MakerWorld/Bambu API.") from exc

            if not isinstance(data, dict):
                raise ValueError("Ugyldigt svar fra MakerWorld/Bambu API.")

            code = data.get("code")
            if code not in (None, 0):
                err = str(data.get("error") or data.get("message") or "").strip()
                raise ValueError(err or "MakerWorld/Bambu returnerede en fejl.")

            return data
    except urllib_error.HTTPError as exc:
        body_text = ""
        try:
            body_text = exc.read(2_000_000).decode("utf-8", "ignore")
        except Exception:
            body_text = ""

        if int(exc.code or 0) == 403 and _makerworld_cloudflare_blocked(body_text):
            raise ValueError("MakerWorld login blev blokeret af Cloudflare challenge på serveren.") from exc

        err = ""
        if body_text:
            try:
                body_data = json.loads(body_text)
                if isinstance(body_data, dict):
                    err = str(body_data.get("error") or body_data.get("message") or "").strip()
            except Exception:
                err = ""
        if not err:
            err = f"MakerWorld/Bambu svarede med HTTP {int(exc.code or 0)}."
        raise ValueError(err) from exc
    except urllib_error.URLError as exc:
        raise ValueError("Kunne ikke kontakte MakerWorld/Bambu fra serveren.") from exc


def _makerworld_authenticated_opener(username: str, password: str) -> Any:
    account = str(username or "").strip()
    secret = str(password or "").strip()
    if not account or not secret:
        raise ValueError("Gem MakerWorld brugernavn og kodeord først.")

    consent_body = {
        "consents": [
            {
                "consent_type": "useragreement",
                "is_consent": True,
                "consent_version": "v4.0.0",
                "consent_content": "User Agreement",
            },
            {
                "consent_type": "privacyPolicy",
                "is_consent": True,
                "consent_version": "v4.0.0",
                "consent_content": "Privacy Policy",
            },
        ]
    }

    if cloudscraper is not None:
        try:
            scraper = cloudscraper.create_scraper(
                browser={
                    "browser": "chrome",
                    "platform": "windows",
                    "mobile": False,
                }
            )
            warmup_resp = scraper.get(
                MAKERWORLD_BAMBU_SIGNIN_PAGE_URL,
                headers={
                    "User-Agent": MAKERWORLD_HTTP_USER_AGENT,
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                },
                timeout=10,
            )
            warmup_text = str(getattr(warmup_resp, "text", "") or "")
            warmup_status = int(getattr(warmup_resp, "status_code", 0) or 0)
            if _makerworld_cloudflare_blocked(warmup_text):
                raise ValueError("Bambu login-side blev blokeret af Cloudflare challenge på serveren.")
            if warmup_status >= 400:
                raise ValueError(f"Bambu login-side svarede med HTTP {warmup_status}.")

            _makerworld_json_request(
                MAKERWORLD_BAMBU_SIGNIN_API_URL,
                opener=scraper,
                method="POST",
                json_payload={
                    "account": account,
                    "password": secret,
                    "consentBody": json.dumps(consent_body, ensure_ascii=False),
                },
                headers={
                    "Origin": "https://bambulab.com",
                    "Referer": "https://bambulab.com/en/sign-in",
                    "X-BBL-Webview-Kind": "native",
                },
                timeout=15,
            )
            return scraper
        except ValueError as exc:
            # Preserve clear credential errors immediately; otherwise try urllib fallback below.
            err_text = str(exc or "").strip().lower()
            if "incorrect account or password" in err_text or "forkert" in err_text:
                raise
        except Exception:
            pass

    cookie_jar = http.cookiejar.CookieJar()
    opener = urllib_request.build_opener(urllib_request.HTTPCookieProcessor(cookie_jar))

    warmup_req = urllib_request.Request(
        MAKERWORLD_BAMBU_SIGNIN_PAGE_URL,
        headers={
            "User-Agent": MAKERWORLD_HTTP_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        },
        method="GET",
    )
    try:
        with opener.open(warmup_req, timeout=10) as resp:
            text = resp.read(300_000).decode("utf-8", "ignore")
            if _makerworld_cloudflare_blocked(text):
                raise ValueError("Bambu login-side blev blokeret af Cloudflare challenge på serveren.")
    except urllib_error.HTTPError as exc:
        body = ""
        try:
            body = exc.read(500_000).decode("utf-8", "ignore")
        except Exception:
            body = ""
        if int(exc.code or 0) == 403 and _makerworld_cloudflare_blocked(body):
            raise ValueError("Bambu login-side blev blokeret af Cloudflare challenge på serveren.") from exc

    _makerworld_json_request(
        MAKERWORLD_BAMBU_SIGNIN_API_URL,
        opener=opener,
        method="POST",
        json_payload={
            "account": account,
            "password": secret,
            "consentBody": json.dumps(consent_body, ensure_ascii=False),
        },
        headers={
            "Origin": "https://bambulab.com",
            "Referer": "https://bambulab.com/en/sign-in",
            "X-BBL-Webview-Kind": "native",
        },
        timeout=15,
    )
    return opener


def _makerworld_fetch_instance_download_payload(instance_id: int, opener: Any, referer_url: str = "") -> dict[str, Any]:
    instance = int(instance_id or 0)
    if instance <= 0:
        raise ValueError("Ugyldigt MakerWorld profile-id.")

    api_url = MAKERWORLD_INSTANCE_FILE_API.format(instance_id=instance)
    query = urllib_parse.urlencode({"type": "download", "fileType": ""})
    full_url = f"{api_url}?{query}"

    return _makerworld_json_request(
        full_url,
        opener=opener,
        method="GET",
        headers={
            "Origin": "https://makerworld.com",
            "Referer": str(referer_url or "https://makerworld.com/en").strip() or "https://makerworld.com/en",
        },
        timeout=15,
    )


def _makerworld_extract_signed_download(payload: dict[str, Any]) -> tuple[str, str]:
    data = payload if isinstance(payload, dict) else {}
    nested_data = data.get("data") if isinstance(data.get("data"), dict) else {}
    f3mf_obj = data.get("f3mf") if isinstance(data.get("f3mf"), dict) else {}
    nested_f3mf = nested_data.get("f3mf") if isinstance(nested_data.get("f3mf"), dict) else {}

    candidates = [
        (data.get("url"), data.get("name")),
        (f3mf_obj.get("url"), f3mf_obj.get("name") or data.get("name")),
        (nested_data.get("url"), nested_data.get("name") or data.get("name")),
        (nested_f3mf.get("url"), nested_f3mf.get("name") or nested_data.get("name") or data.get("name")),
    ]

    for candidate_url, candidate_name in candidates:
        download_url = str(candidate_url or "").strip()
        if not download_url:
            continue
        return download_url, str(candidate_name or "").strip()

    raise ValueError("MakerWorld returnerede ingen fil-URL til download.")


def _makerworld_safe_download_name(name: str, signed_url: str, instance_id: int, fallback_title: str = "") -> str:
    candidates = [
        str(name or "").strip(),
        Path(urllib_parse.urlparse(str(signed_url or "").strip()).path).name,
        str(fallback_title or "").strip(),
    ]
    filename = ""
    for value in candidates:
        safe = sanitize_filename(value)
        if safe:
            filename = safe
            break

    if not filename:
        filename = f"makerworld-{int(instance_id or 0)}.3mf"

    if not Path(filename).suffix:
        filename = f"{filename}.3mf"

    return sanitize_filename(filename)


def _makerworld_download_signed_file(
    signed_url: str,
    target_path: Path,
    timeout: int = 60,
    opener: Optional[Any] = None,
) -> None:
    url = str(signed_url or "").strip()
    if not url:
        raise ValueError("MakerWorld signerede fil-URL mangler.")

    request_headers = {
        "Accept": "*/*",
        "User-Agent": MAKERWORLD_HTTP_USER_AGENT,
        "Referer": "https://makerworld.com/",
    }

    if opener is not None and hasattr(opener, "request") and not hasattr(opener, "open"):
        try:
            response = opener.get(url, headers=request_headers, timeout=timeout, stream=True)
        except Exception as exc:
            raise ValueError("Kunne ikke hente MakerWorld filen.") from exc

        with closing(response):
            status_code = int(getattr(response, "status_code", 0) or 0)
            content_type = str(getattr(response, "headers", {}).get("content-type") or "").lower()
            if status_code >= 400:
                body_text = ""
                try:
                    body_text = str(getattr(response, "text", "") or "")[:500_000]
                except Exception:
                    body_text = ""
                if status_code == 403 and _makerworld_cloudflare_blocked(body_text):
                    raise ValueError("MakerWorld download blev blokeret af Cloudflare challenge.")

                err = ""
                if body_text:
                    try:
                        body_data = json.loads(body_text)
                        if isinstance(body_data, dict):
                            err = str(body_data.get("error") or body_data.get("message") or "").strip()
                    except Exception:
                        err = ""
                if not err:
                    err = f"MakerWorld download fejlede med HTTP {status_code}."
                raise ValueError(err)

            if content_type.startswith("text/") or "application/json" in content_type:
                body = ""
                try:
                    body = str(getattr(response, "text", "") or "")[:500_000]
                except Exception:
                    body = ""
                if _makerworld_cloudflare_blocked(body):
                    raise ValueError("MakerWorld download blev blokeret af Cloudflare challenge.")
                err = ""
                if body:
                    try:
                        data = json.loads(body)
                        if isinstance(data, dict):
                            err = str(data.get("error") or data.get("message") or body).strip()
                    except Exception:
                        err = body.strip()
                raise ValueError(err or "MakerWorld returnerede ikke en binær fil til download.")

            target_path.parent.mkdir(parents=True, exist_ok=True)
            with target_path.open("wb") as out_file:
                for chunk in response.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        out_file.write(chunk)

        if not target_path.exists() or not target_path.is_file() or int(target_path.stat().st_size) <= 0:
            raise ValueError("MakerWorld fil-download gav tom fil.")
        return

    req = urllib_request.Request(
        url,
        headers=request_headers,
        method="GET",
    )

    target_path.parent.mkdir(parents=True, exist_ok=True)
    with urllib_request.urlopen(req, timeout=timeout) as resp:
        content_type = str(resp.headers.get("content-type") or "").lower()
        if "application/json" in content_type or content_type.startswith("text/"):
            body = resp.read(500_000).decode("utf-8", "ignore")
            err = ""
            if body:
                try:
                    data = json.loads(body)
                    if isinstance(data, dict):
                        err = str(data.get("error") or data.get("message") or body).strip()
                except Exception:
                    err = body.strip()
            raise ValueError(err or "MakerWorld returnerede ikke en binær fil til download.")

        with target_path.open("wb") as out_file:
            shutil.copyfileobj(resp, out_file, length=1024 * 1024)

    if not target_path.exists() or not target_path.is_file() or int(target_path.stat().st_size) <= 0:
        raise ValueError("MakerWorld fil-download gav tom fil.")


def _makerworld_import_instance_to_folder(
    instance_id: int,
    opener: Any,
    folder_path: str,
    uploaded_by: str,
    referer_url: str = "",
    fallback_title: str = "",
) -> sqlite3.Row:
    payload = _makerworld_fetch_instance_download_payload(instance_id, opener=opener, referer_url=referer_url)
    signed_url, suggested_name = _makerworld_extract_signed_download(payload)
    filename = _makerworld_safe_download_name(suggested_name, signed_url, instance_id, fallback_title=fallback_title)

    if not _is_allowed_primary_3d_upload(filename):
        raise ValueError(_unsupported_primary_3d_upload_error(filename))

    suffix = str(Path(filename).suffix or ".3mf").lower()
    tmp_path = (TUS_TMP_DIR / f"makerworld-import-{int(instance_id)}-{secrets.token_hex(8)}{suffix}").resolve()
    if not _is_relative_to(TUS_TMP_DIR, tmp_path):
        raise ValueError("Ugyldig intern download-sti.")

    try:
        _makerworld_download_signed_file(signed_url, tmp_path, opener=opener)
        return commit_uploaded_file(
            source_path=tmp_path,
            folder_path=folder_path,
            original_name=filename,
            uploaded_by=str(uploaded_by or ""),
            upload_client_id=None,
        )
    finally:
        try:
            if tmp_path.exists() and tmp_path.is_file():
                tmp_path.unlink(missing_ok=True)
        except Exception:
            pass


def get_share_folders(conn: sqlite3.Connection, share_id: int, fallback_folder: str) -> list[str]:
    rows = conn.execute(
        "SELECT folder_path FROM share_link_folders WHERE share_id=? ORDER BY folder_path",
        (int(share_id),),
    ).fetchall()
    out: list[str] = []
    for row in rows:
        path = normalize_folder_path(str(row["folder_path"] or ""))
        if path and path not in out:
            out.append(path)
    fallback = normalize_folder_path(fallback_folder)
    if fallback and fallback not in out:
        out.append(fallback)
    return out


def _share_row_printed_only(share_row: sqlite3.Row) -> bool:
    return bool(int(share_row["printed_only"] or 0))


def _share_row_allows_file_id(share_row: sqlite3.Row, file_id: int) -> bool:
    allowed_ids = _share_row_file_ids(share_row)
    if not allowed_ids:
        return True
    return int(file_id) in set(allowed_ids)


def resolve_share(token: str) -> Optional[sqlite3.Row]:
    digest = token_digest(token)
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT * FROM share_links WHERE token_hash=? OR token_plain=? LIMIT 1",
            (digest, str(token or "")),
        ).fetchone()
    return row


def share_session_key(share_id: int) -> str:
    return f"share_auth_{int(share_id)}"


def share_visitor_key(share_id: int) -> str:
    return f"share_visitor_{int(share_id)}"


def share_access(
    token: str,
    required: str = "view",
) -> Tuple[Optional[sqlite3.Row], Optional[dict], list[str]]:
    row = resolve_share(token)
    if row is None:
        return None, {"ok": False, "error": "Share-link er ugyldigt."}, []

    if int(row["revoked"] or 0):
        return None, {"ok": False, "error": "Share-link er deaktiveret."}, []

    if share_is_expired(row["expires_at"]):
        return None, {"ok": False, "error": "Share-link er udløbet."}, []

    permission = str(row["permission"] or "view")
    if not permission_allows(permission, required):
        return None, {"ok": False, "error": "Mangler rettighed til denne handling."}, []

    share_id = int(row["id"])
    with closing(get_conn()) as conn:
        folders = get_share_folders(conn, share_id, str(row["folder_path"] or ""))

    requires_password = bool(str(row["password_hash"] or "").strip())
    if requires_password:
        if not session.get(share_session_key(share_id), False):
            return None, {
                "ok": False,
                "error": "Kode er påkrævet for dette link.",
                "requires_auth": True,
                "require_visitor_name": bool(int(row["require_visitor_name"] or 0)),
            }, folders

    if int(row["require_visitor_name"] or 0):
        visitor_name = str(session.get(share_visitor_key(share_id)) or "").strip()
        if not visitor_name:
            return None, {
                "ok": False,
                "error": "Besøgernavn er påkrævet for dette link.",
                "requires_auth": True,
                "require_visitor_name": True,
            }, folders

    return row, None, folders


def touch_share_used(share_id: int) -> None:
    with closing(get_conn()) as conn:
        conn.execute(
            "UPDATE share_links SET last_used_at=? WHERE id=?",
            (now_iso(), int(share_id)),
        )
        conn.commit()


def build_share_url(token: str, use_external_base_url: bool = False) -> str:
    base = request.host_url.rstrip("/")
    if use_external_base_url:
        external = str(get_setting("external_base_url", "")).strip().rstrip("/")
        if external:
            base = external
    return f"{base}/s/{token}"


def build_profile_signup_url(token: str) -> str:
    base = str(get_setting("external_base_url", "") or "").strip().rstrip("/")
    if not base:
        base = request.host_url.rstrip("/")
    return f"{base}/opret/{str(token or '').strip()}"


def _profile_signup_link_is_active(row: sqlite3.Row) -> bool:
    if row is None:
        return False
    if bool(int(row["revoked"] or 0)):
        return False
    if str(row["used_at"] or "").strip():
        return False
    return True


def _profile_signup_link_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    token = str(row["token_plain"] or "").strip()
    revoked = bool(int(row["revoked"] or 0))
    used_at = str(row["used_at"] or "")
    if revoked:
        status = "revoked"
        status_label = "Fjernet"
    elif used_at:
        status = "used"
        status_label = "Brugt"
    else:
        status = "active"
        status_label = "Aktiv"
    return {
        "id": int(row["id"]),
        "link": build_profile_signup_url(token) if token and status == "active" else "",
        "status": status,
        "status_label": status_label,
        "created_by": str(row["created_by"] or ""),
        "created_at": str(row["created_at"] or ""),
        "used_at": used_at,
    }


def _profile_signup_request_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    language = normalize_user_language(_row_value(row, "language", DEFAULT_USER_LANGUAGE))
    return {
        "id": int(row["id"]),
        "link_id": int(row["link_id"] or 0),
        "username": str(row["username"] or ""),
        "first_name": str(row["first_name"] or ""),
        "last_initial": str(row["last_initial"] or ""),
        "language": language,
        "language_label": user_language_label(language),
        "display_name": user_display_name(row["first_name"], row["last_initial"], row["username"]),
        "status": str(row["status"] or "pending"),
        "created_at": str(row["created_at"] or ""),
    }


def _resolve_active_profile_signup_link(token: str) -> Optional[sqlite3.Row]:
    digest = token_digest(token)
    with closing(get_conn()) as conn:
        row = conn.execute(
            """
            SELECT *
            FROM profile_signup_links
            WHERE token_hash=? OR token_plain=?
            LIMIT 1
            """,
            (digest, str(token or "")),
        ).fetchone()
    if row is None or not _profile_signup_link_is_active(row):
        return None
    return row


_run_startup_preflight()

app = Flask(__name__)
app.secret_key = _load_or_create_secret()
with app.app_context(), closing(get_conn()) as _printer_db:
    printer_store.migrate(_printer_db)
    _printer_db.commit()


_SESSION_COOKIE_SAMESITE = str(os.getenv("SESSION_COOKIE_SAMESITE", "Lax") or "Lax").strip().capitalize()
if _SESSION_COOKIE_SAMESITE not in {"Lax", "Strict", "None"}:
    _SESSION_COOKIE_SAMESITE = "Lax"

app.config.update(
    SESSION_COOKIE_NAME=os.getenv("SESSION_COOKIE_NAME", "fjord3d_session"),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE=_SESSION_COOKIE_SAMESITE,
    SESSION_COOKIE_SECURE=parse_bool(os.getenv("SESSION_COOKIE_SECURE", "0")),
    REMEMBER_COOKIE_NAME=os.getenv("REMEMBER_COOKIE_NAME", "fjord3d_remember"),
    REMEMBER_COOKIE_HTTPONLY=True,
    REMEMBER_COOKIE_SAMESITE=_SESSION_COOKIE_SAMESITE,
    REMEMBER_COOKIE_SECURE=parse_bool(os.getenv("REMEMBER_COOKIE_SECURE", "0")),
)

SECURITY_CONTENT_SECURITY_POLICY = "; ".join(
    (
        "default-src 'self'",
        "script-src 'self' https://unpkg.com https://cdn.jsdelivr.net https://esm.sh",
        "script-src-elem 'self' https://unpkg.com https://cdn.jsdelivr.net https://esm.sh",
        "style-src 'self'",
        "img-src 'self' data: blob: https://makerworld.com https://www.makerworld.com https://bambulab.com https://www.bambulab.com https://api.bambulab.com https://media.printables.com https://files.printables.com https://cdn.printables.com",
        "font-src 'self' data:",
        "connect-src 'self'",
        "media-src 'self' blob: data:",
        "worker-src 'self' blob:",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    )
)


def _apply_no_store_cache_headers(response: Any) -> None:
    if request.endpoint == "static":
        return
    response.headers.setdefault("Cache-Control", "no-store, max-age=0")
    response.headers.setdefault("Pragma", "no-cache")
    response.headers.setdefault("Expires", "0")


@app.after_request
def add_security_headers(response: Any) -> Any:
    response.headers.setdefault("Content-Security-Policy", SECURITY_CONTENT_SECURITY_POLICY)
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
    response.headers.setdefault("X-Permitted-Cross-Domain-Policies", "none")
    if parse_bool(os.getenv("HSTS_ENABLED", "0")):
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    _apply_no_store_cache_headers(response)
    return response

# Serve common browser icon endpoints explicitly to ensure favicon shows
@app.route("/favicon.ico")
def _serve_favicon() -> Any:
    path = ROOT_DIR / "static" / "logos" / "web" / "favicon.ico"
    if not path.exists():
        # Fallback to PNG if ICO is missing
        png_path = ROOT_DIR / "static" / "logos" / "web" / "favicon-32x32.png"
        if png_path.exists():
            return send_file(str(png_path), mimetype="image/png")
        return ("", 404)
    return send_file(str(path), mimetype="image/x-icon")


@app.route("/apple-touch-icon.png")
def _serve_apple_touch_icon() -> Any:
    path = ROOT_DIR / "static" / "logos" / "web" / "apple-touch-icon.png"
    if not path.exists():
        return ("", 404)
    return send_file(str(path), mimetype="image/png")


@app.route("/robots.txt")
def robots_txt() -> Any:
    body = "\n".join(
        (
            "User-agent: *",
            "Disallow: /api/",
            "Disallow: /login",
            "Disallow: /setup",
            "Disallow: /logout",
            "Allow: /static/",
            "Content-Signal: search=yes,ai-train=no",
            "",
        )
    )
    response = make_response(body)
    response.mimetype = "text/plain"
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


@app.get("/api/file/<int:file_id>/preview_model")
@login_required
def api_file_preview_model(file_id: int):
    with closing(get_conn()) as conn:
        row = conn.execute("SELECT * FROM files WHERE id=?", (int(file_id),)).fetchone()
    if row is None:
        return jsonify({"ok": False, "error": "File not found"}), 404

    if not user_can_access_file(current_user, row, "view"):
        return jsonify(ok=False, error="Ingen adgang"), 403
    try:
        path = _ensure_preview_glb_for_row(row)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Preview error: {exc}"}), 500
    if not path or not path.exists():
        return jsonify({"ok": False, "error": "Preview not available"}), 404
    return send_file(str(path), mimetype="model/gltf-binary")


@app.get("/api/share/<token>/file/<int:file_id>/preview_model")
def api_share_file_preview_model(token: str, file_id: int):
    file_row, err, share_row, _ = _share_file_row(token, file_id, "view")
    if err is not None:
        status = 401 if err.get("requires_auth") else 403
        return jsonify(err), status

    try:
        path = _ensure_preview_glb_for_row(file_row)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Preview error: {exc}"}), 500
    if not path or not path.exists():
        return jsonify({"ok": False, "error": "Preview not available"}), 404
    touch_share_used(int(share_row["id"]))
    return send_file(str(path), mimetype="model/gltf-binary")

login_manager = LoginManager(app)
login_manager.login_view = "login"

STATIC_CACHE_BUSTER_RE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")


def _static_asset_query_is_valid() -> bool:
    if request.endpoint != "static" or not request.args:
        return True
    query_keys = set(request.args.keys())
    static_filename = str((request.view_args or {}).get("filename") or "")
    if static_filename.startswith("guide-gifs/") and static_filename.lower().endswith(".gif"):
        if not query_keys.issubset({"v", "_guide_play"}):
            return False
        for key in query_keys:
            values = request.args.getlist(key)
            if len(values) != 1 or not STATIC_CACHE_BUSTER_RE.fullmatch(str(values[0] or "")):
                return False
        return True
    if query_keys != {"v"}:
        return False
    values = request.args.getlist("v")
    return len(values) == 1 and bool(STATIC_CACHE_BUSTER_RE.fullmatch(str(values[0] or "")))


@app.before_request
def static_asset_query_guard():
    if request.endpoint == "static" and not _static_asset_query_is_valid():
        return ("", 404)
    return None


@app.context_processor
def inject_template_globals():
    app_lang = DEFAULT_USER_LANGUAGE
    try:
        if current_user.is_authenticated:
            app_lang = normalize_user_language(getattr(current_user, "language", DEFAULT_USER_LANGUAGE))
    except Exception:
        app_lang = DEFAULT_USER_LANGUAGE
    return {
        "app_build": APP_BUILD,
        "local_tus": (ROOT_DIR / "static" / "vendor" / "tus.min.js").is_file(),
        "ui_version_marker": UI_VERSION_MARKER,
        "app_lang": app_lang,
        "language_options": USER_LANGUAGE_OPTIONS,
        "default_language": DEFAULT_USER_LANGUAGE,
    }


@login_manager.user_loader
def load_user(user_id: str) -> Optional[User]:
    try:
        uid = int(user_id)
    except Exception:
        return None
    return get_user_by_id(uid)


@login_manager.unauthorized_handler
def unauthorized_handler():
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    return redirect(url_for("login"))


@app.before_request
def setup_guard():
    if request.endpoint == "static":
        return None

    user_count = users_count()
    if user_count > 0:
        _ensure_install_state_for_existing_users()
    if user_count == 0 and _fjordhub_managed():
        if request.endpoint not in {"login", "login_change_password", "hub_login", "api_health", "robots_txt"}:
            return redirect(url_for("login"))
        return None
    if user_count == 0 and _install_state_exists() and request.endpoint not in {"setup", "api_health", "robots_txt"}:
        return _setup_locked_response()
    if user_count == 0 and request.endpoint not in {"setup", "api_health", "robots_txt"}:
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": "Konto skal oprettes først."}), 503
        return redirect(url_for("setup"))

    return None


@app.route("/api/health")
def api_health():
    users_value: Optional[int] = None
    db_ok = True
    db_error = ""
    try:
        users_value = users_count()
    except Exception as exc:
        db_ok = False
        db_error = str(exc)

    payload: Dict[str, Any] = {
        "ok": True,
        "db_ok": db_ok,
        "service": "fjord3d",
        "users": users_value,
        "data_dir": str(DATA_DIR),
        "upload_root": str(UPLOAD_ROOT),
        "thumbs_dir": str(THUMBS_DIR),
    }
    if db_error:
        payload["db_error"] = db_error[:240]
    return jsonify(payload)


@app.get("/api/slice/status")
@login_required
def api_slice_status():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403
    with closing(get_conn()) as conn:
        active = conn.execute(
            "SELECT id, slice_status, slice_job_id FROM files WHERE slice_status IN ('queued','processing')"
        ).fetchall()
    with SLICER_LOCK:
        stats = dict(SLICER_STATS)
    processing = [row["id"] for row in active if row["slice_status"] == "processing"]
    stats["processing"] = len(processing)
    stats["queued"] = len(active) - len(processing)
    stats["total"] = stats["completed"] + stats["errors"] + stats["canceled"] + len(active)
    return jsonify(ok=True, data={"stats": stats, "processing_ids": processing,
                                  "jobs": {row["id"]: row["slice_job_id"] for row in active}})


@app.post("/api/files/<int:file_id>/slice/cancel")
@login_required
def api_slice_cancel(file_id: int):
    if not current_user.is_admin:
        return jsonify(ok=False, error="Kun admin kan stoppe slicing"), 403
    with closing(get_conn()) as conn:
        row = conn.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
    if row is None:
        return jsonify(ok=False, error="Filen findes ikke"), 404
    if not user_can_access_file(current_user, row, "upload"):
        return jsonify(ok=False, error="Ingen adgang til filen"), 403
    job_id = request.args.get("job_id") or row["slice_job_id"]
    if not _set_file_slice_state(file_id, "canceled", actor=current_user.username, job_id=job_id):
        return jsonify(ok=False, error="Jobbet er afsluttet, erstattet eller ved at blive gemt"), 409
    return jsonify(ok=True, canceled=True, file_id=file_id)


@app.route("/setup", methods=["GET", "POST"])
def setup():
    if users_count() > 0:
        _ensure_install_state_for_existing_users()
        return redirect(url_for("login"))
    if _fjordhub_managed():
        return redirect(url_for("login"))
    if _install_state_exists():
        return _setup_locked_response()

    error = ""
    if request.method == "POST":
        first_name = str(request.form.get("first_name") or "").strip()
        last_name = str(request.form.get("last_name") or "").strip()
        username = str(request.form.get("username") or "").strip()
        password = str(request.form.get("password") or "")
        password2 = str(request.form.get("password2") or "")
        language = normalize_user_language(request.form.get("language"))
        if not first_name or not last_name or not username or not password:
            error = "Navn, efternavn, brugernavn og adgangskode er påkrævet."
        elif password != password2:
            error = "Adgangskoderne matcher ikke."
        else:
            try:
                create_user(
                    username,
                    password,
                    role="admin",
                    first_name=first_name,
                    last_name=last_name,
                    language=language,
                    require_name=True,
                )
                _mark_install_initialized("first-admin-created")
                return redirect(url_for("login", created="1"))
            except sqlite3.IntegrityError:
                error = "Brugernavnet findes allerede."
            except ValueError as exc:
                error = str(exc)
            except Exception as exc:
                error = f"Kunne ikke oprette bruger: {exc}"

    selected_language = normalize_user_language(request.form.get("language") if request.method == "POST" else DEFAULT_USER_LANGUAGE)
    return render_template("setup.html", error=error, selected_language=selected_language)


LOGIN_CSRF_SESSION_KEY = "_login_csrf_token"
LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_SECONDS = 300
LOGIN_FAILURES: dict[str, list[float]] = {}
LOGIN_FAILURES_LOCK = threading.Lock()


def _login_rate_key() -> str:
    return str(request.remote_addr or "unknown")


def _login_rate_limited() -> bool:
    key, now = _login_rate_key(), time.monotonic()
    with LOGIN_FAILURES_LOCK:
        recent = [stamp for stamp in LOGIN_FAILURES.get(key, []) if now - stamp < LOGIN_WINDOW_SECONDS]
        if recent:
            LOGIN_FAILURES[key] = recent
        else:
            LOGIN_FAILURES.pop(key, None)
        return len(recent) >= LOGIN_MAX_FAILURES


def _record_login_failure() -> None:
    key, now = _login_rate_key(), time.monotonic()
    with LOGIN_FAILURES_LOCK:
        recent = [stamp for stamp in LOGIN_FAILURES.get(key, []) if now - stamp < LOGIN_WINDOW_SECONDS]
        if key not in LOGIN_FAILURES and len(LOGIN_FAILURES) >= 4096:
            oldest = next(iter(LOGIN_FAILURES), None)
            if oldest is not None:
                LOGIN_FAILURES.pop(oldest, None)
        LOGIN_FAILURES[key] = recent + [now]


def _clear_login_failures() -> None:
    with LOGIN_FAILURES_LOCK:
        LOGIN_FAILURES.pop(_login_rate_key(), None)


def _new_login_csrf_token() -> str:
    token = secrets.token_urlsafe(32)
    session[LOGIN_CSRF_SESSION_KEY] = token
    return token


def _login_csrf_token() -> str:
    token = str(session.get(LOGIN_CSRF_SESSION_KEY) or "")
    if token:
        return token
    return _new_login_csrf_token()


def _login_csrf_token_valid(token: str) -> bool:
    expected = str(session.get(LOGIN_CSRF_SESSION_KEY) or "")
    return bool(expected and token and secrets.compare_digest(expected, token))


@app.route("/login", methods=["GET", "POST"])
def login():
    if _fjordhub_managed():
        if current_user.is_authenticated:
            return redirect(url_for("index"))
        error = ""
        created = str(request.args.get("created") or "") == "1"
        csrf_token = _login_csrf_token()
        if request.method == "POST":
            if not _login_csrf_token_valid(str(request.form.get("csrf_token") or "")):
                error = "Sessionen er udløbet. Prøv igen."
                csrf_token = _new_login_csrf_token()
            else:
                username = str(request.form.get("username") or "").strip()
                password = str(request.form.get("password") or "")
                if _login_rate_limited():
                    return render_template(
                        "login.html", error="For mange mislykkede forsøg. Vent fem minutter.",
                        created=created, csrf_token=csrf_token), 429
                local_user = fetch_user_by_username(username)
                if local_user is not None and not local_user.is_admin:
                    with closing(get_conn()) as conn:
                        row = conn.execute(
                            "SELECT password_hash FROM users WHERE id=?",
                            (int(local_user.id),),
                        ).fetchone()
                    if row and check_password_hash(str(row["password_hash"]), password):
                        try:
                            prepare_user_daily_folders(local_user)
                        except Exception:
                            pass
                        _clear_login_failures()
                        session.pop(LOGIN_CSRF_SESSION_KEY, None)
                        login_user(local_user)
                        return redirect(url_for("index"))

                hub_user = _hub_authenticate(username, password)
                if hub_user:
                    if hub_user.get("email_required") or hub_user.get("must_change_password"):
                        return render_template("login.html", email_required=hub_user.get("email_required"), password_required=hub_user.get("must_change_password"), error=hub_user.get("email_error") or "Første login: Udfyld oplysningerne og vælg din egen adgangskode.", csrf_token=csrf_token)
                    if hub_user.get("must_change_password"):
                        # Første login efter oprettelse: brugeren skal selv vælge en ny adgangskode
                        return render_template(
                            "login.html", force_password_change=True, fpc_username=username,
                            fpc_current=password, csrf_token=csrf_token)
                    user = _ensure_managed_local_user(hub_user)
                    session['hub_user_id'] = int(hub_user['id'])
                    try:
                        ensure_user_storage_ready(user)
                    except Exception:
                        pass
                    _clear_login_failures()
                    session.pop(LOGIN_CSRF_SESSION_KEY, None)
                    login_user(user)
                    return redirect(url_for("index"))
                _record_login_failure()
                error = "Forkert brugernavn/kode eller ingen adgang til Fjord3D."
        return render_template("login.html", error=error, created=created, csrf_token=csrf_token)
    if users_count() == 0:
        if _install_state_exists():
            return redirect(url_for("setup"))
        return redirect(url_for("setup"))
    _ensure_install_state_for_existing_users()

    if current_user.is_authenticated:
        return redirect(url_for("index"))

    error = ""
    created = str(request.args.get("created") or "") == "1"
    csrf_token = _login_csrf_token()

    if request.method == "POST":
        if not _login_csrf_token_valid(str(request.form.get("csrf_token") or "")):
            error = "Sessionen er udløbet. Prøv igen."
            csrf_token = _new_login_csrf_token()
        else:
            username = str(request.form.get("username") or "").strip()
            password = str(request.form.get("password") or "")
            if _login_rate_limited():
                return render_template(
                    "login.html", error="For mange mislykkede forsøg. Vent fem minutter.",
                    created=created, csrf_token=csrf_token), 429
            user = fetch_user_by_username(username)
            if user is None:
                _record_login_failure()
                error = "Forkert brugernavn eller kode."
            else:
                with closing(get_conn()) as conn:
                    row = conn.execute(
                        "SELECT password_hash FROM users WHERE id=?",
                        (int(user.id),),
                    ).fetchone()
                if row and check_password_hash(str(row["password_hash"]), password):
                    try:
                        if user.is_admin:
                            ensure_user_storage_ready(user)
                        else:
                            prepare_user_daily_folders(user)
                    except Exception:
                        pass
                    _clear_login_failures()
                    session.pop(LOGIN_CSRF_SESSION_KEY, None)
                    login_user(user)
                    return redirect(url_for("index"))
                _record_login_failure()
                error = "Forkert brugernavn eller kode."

    return render_template("login.html", error=error, created=created, csrf_token=csrf_token)


@app.route("/login/change-password", methods=["POST"])
def login_change_password():
    """Tvungent kodeskift ved første login for FjordHub-styrede brugere."""
    if not _fjordhub_managed():
        return redirect(url_for("login"))
    if current_user.is_authenticated:
        return redirect(url_for("index"))
    csrf_token = _login_csrf_token()
    if not _login_csrf_token_valid(str(request.form.get("csrf_token") or "")):
        return render_template(
            "login.html", error="Sessionen er udløbet. Prøv igen.", created=False,
            csrf_token=_new_login_csrf_token())
    username = str(request.form.get("username") or "").strip()
    current_password = str(request.form.get("current_password") or "")
    new_password = str(request.form.get("new_password") or "")
    new_password2 = str(request.form.get("new_password2") or "")
    if not username or not current_password:
        return redirect(url_for("login"))

    def _fpc_response(error_text: str):
        return render_template(
            "login.html", force_password_change=True, fpc_username=username,
            fpc_current=current_password, error=error_text, csrf_token=csrf_token)

    if new_password != new_password2:
        return _fpc_response("De nye adgangskoder matcher ikke.")
    if len(new_password) < 6:
        return _fpc_response("Adgangskoden skal være mindst 6 tegn.")
    result = _hub_change_password(username, current_password, new_password)
    hub_user = result.get("user") if result.get("ok") and isinstance(result.get("user"), dict) else None
    if not hub_user:
        return _fpc_response(str(result.get("error") or "Kunne ikke skifte adgangskoden."))
    user = _ensure_managed_local_user(hub_user)
    session['hub_user_id'] = int(hub_user['id'])
    try:
        ensure_user_storage_ready(user)
    except Exception:
        pass
    session.pop(LOGIN_CSRF_SESSION_KEY, None)
    login_user(user)
    return redirect(url_for("index"))


@app.route("/opret/<token>", methods=["GET", "POST"])
def profile_signup(token: str):
    if users_count() == 0:
        return redirect(url_for("setup"))

    link_row = _resolve_active_profile_signup_link(token)
    if link_row is None:
        return render_template(
            "profile_signup.html",
            valid=False,
            submitted=False,
            error="Oprettelseslinket er ugyldigt, brugt eller fjernet.",
        ), 404

    error = ""
    if request.method == "POST":
        first_name = str(request.form.get("first_name") or "").strip()
        last_name = str(request.form.get("last_name") or "").strip()
        username = str(request.form.get("username") or "").strip()
        password = str(request.form.get("password") or "")
        password2 = str(request.form.get("password2") or "")
        language = normalize_user_language(request.form.get("language"))

        if password != password2:
            error = "Adgangskoderne matcher ikke."
        else:
            try:
                clean_username = normalize_username(username)
                clean_first_name = normalize_person_name(first_name, "Navn", required=True, forbid_email=True)
                clean_last_initial = last_name_to_initial(last_name, required=True, forbid_email=True)
                if len(password) < 4:
                    raise ValueError("Password skal være mindst 4 tegn.")
                pwd_hash = generate_password_hash(password)
                now = now_iso()

                with closing(get_conn()) as conn:
                    existing_user = conn.execute(
                        "SELECT id FROM users WHERE lower(username)=lower(?) LIMIT 1",
                        (clean_username,),
                    ).fetchone()
                    if existing_user is not None:
                        raise ValueError("Brugernavnet findes allerede.")

                    existing_pending = conn.execute(
                        """
                        SELECT id
                        FROM profile_signup_requests
                        WHERE status='pending' AND lower(username)=lower(?)
                        LIMIT 1
                        """,
                        (clean_username,),
                    ).fetchone()
                    if existing_pending is not None:
                        raise ValueError("Der afventer allerede en oprettelse med dette brugernavn.")

                    current_link = conn.execute(
                        """
                        SELECT *
                        FROM profile_signup_links
                        WHERE id=? AND revoked=0 AND (used_at IS NULL OR TRIM(used_at)='')
                        LIMIT 1
                        """,
                        (int(link_row["id"]),),
                    ).fetchone()
                    if current_link is None:
                        raise ValueError("Oprettelseslinket er allerede brugt eller fjernet.")

                    cur = conn.execute(
                        """
                        INSERT INTO profile_signup_requests(
                            link_id, username, first_name, last_initial,
                            language, password_hash, status, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
                        """,
                        (
                            int(link_row["id"]),
                            clean_username,
                            clean_first_name,
                            clean_last_initial,
                            language,
                            pwd_hash,
                            now,
                        ),
                    )
                    request_id = int(cur.lastrowid)
                    conn.execute(
                        """
                        UPDATE profile_signup_links
                        SET used_at=?, used_request_id=?
                        WHERE id=?
                        """,
                        (now, request_id, int(link_row["id"])),
                    )
                    conn.commit()

                log_activity(
                    kind="user",
                    action="signup-request",
                    message=f"Ny brugeroprettelse afventer godkendelse: {clean_username}",
                    level="info",
                    target=clean_username,
                    actor="oprettelseslink",
                )
                return render_template("profile_signup.html", valid=True, submitted=True, error="")
            except sqlite3.IntegrityError:
                error = "Oprettelseslinket er allerede brugt."
            except ValueError as exc:
                error = str(exc)
            except Exception as exc:
                error = f"Kunne ikke sende oprettelsen: {exc}"

    selected_language = normalize_user_language(request.form.get("language") if request.method == "POST" else DEFAULT_USER_LANGUAGE)
    return render_template("profile_signup.html", valid=True, submitted=False, error=error, selected_language=selected_language)


@app.route("/logout")
@login_required
def logout():
    session.pop("bambu_client", None)
    session.pop("studio_session", None)
    logout_user()
    return redirect(url_for("login"))


@app.route("/hub-login")
def hub_login():
    if not _fjordhub_managed():
        return redirect(url_for("login"))
    token = request.args.get("token", "").strip()
    if not token:
        return redirect(url_for("login"))
    result = _hub_api("/api/hub/sso-verify", {"token": token}, method="GET")
    if not result.get("ok"):
        app.logger.warning("FjordHub SSO verify failed: %s", result.get("error") or result)
        return redirect(url_for("login"))
    try:
        user = _ensure_managed_local_user(result)
        session['hub_user_id'] = int(result['id'])
        ensure_user_storage_ready(user)
    except Exception:
        app.logger.exception("FjordHub SSO login failed")
        return redirect(url_for("login"))
    session.pop(LOGIN_CSRF_SESSION_KEY, None)
    login_user(user)
    return redirect(url_for("index"))


@app.route("/")
@login_required
def index():
    default_folder = normalize_folder_path(str(current_user.home_folder or ""))
    daily_folder = ""
    try:
        if current_user.is_admin:
            default_folder = ensure_user_storage_ready(current_user)
        else:
            default_folder = ensure_user_storage_ready(current_user)
            daily_folder = prepare_user_daily_folders(current_user)
    except Exception:
        pass
    return render_template(
        "index.html",
        username=current_user.username,
        role=current_user.role,
        home_folder=default_folder,
        daily_folder=daily_folder,
        language=normalize_user_language(getattr(current_user, "language", DEFAULT_USER_LANGUAGE)),
        slicing_disabled="1" if SLICING_DISABLED else "0",
    )


@app.post("/api/me/change-password")
@login_required
def api_me_change_password():
    body = request.get_json(silent=True) or {}
    current_pwd = str(body.get("current_password") or "")
    new_pwd = str(body.get("new_password") or "")
    if len(new_pwd) < 4:
        return jsonify({"ok": False, "error": "Ny adgangskode skal være mindst 4 tegn"}), 400

    with closing(get_conn()) as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE id=?", (int(current_user.id),)).fetchone()
        if row is None:
            return jsonify({"ok": False, "error": "Bruger findes ikke"}), 404
        if not check_password_hash(str(row["password_hash"]), current_pwd):
            return jsonify({"ok": False, "error": "Nuværende adgangskode er forkert"}), 400
        conn.execute(
            "UPDATE users SET password_hash=?, updated_at=? WHERE id=?",
            (generate_password_hash(new_pwd), now_iso(), int(current_user.id)),
        )
        conn.commit()

    log_activity(
        kind="user",
        action="change-password",
        message="Adgangskode opdateret",
        level="info",
        actor=str(current_user.username or ""),
        target=str(current_user.username or ""),
    )
    return jsonify({"ok": True})


@app.post("/api/me/onboarding/seen")
@login_required
def api_me_onboarding_seen():
    with closing(get_conn()) as conn:
        conn.execute(
            "UPDATE users SET app_onboarding_seen_v1=1 WHERE id=?",
            (int(current_user.id),),
        )
        conn.commit()
    return jsonify({"ok": True})


@app.post("/api/me/onboarding/preferences")
@login_required
def api_me_onboarding_preferences():
    body = request.get_json(silent=True) or {}
    enabled = bool(parse_bool(body.get("enabled")))

    with closing(get_conn()) as conn:
        # Keep the first-run completion flag separate from the user's auto-show preference.
        conn.execute(
            """
            UPDATE users
            SET app_onboarding_enabled=?
            WHERE id=?
            """,
            (1 if enabled else 0, int(current_user.id)),
        )
        conn.commit()

    return jsonify({"ok": True, "onboarding": _load_user_onboarding_profile(int(current_user.id))})


@app.route("/api/me")
@login_required
def api_me():
    daily_folder = ""
    if not current_user.is_admin:
        try:
            daily_folder = ensure_user_daily_upload_folder(current_user)
        except Exception:
            daily_folder = ""
    sms_profile = _load_user_sms_profile(int(current_user.id))
    onboarding_profile = _load_user_onboarding_profile(int(current_user.id))
    return jsonify(
        {
            "ok": True,
            "user": {
                "id": int(current_user.id),
                "username": str(current_user.username),
                "first_name": str(current_user.first_name or ""),
                "last_initial": str(current_user.last_initial or ""),
                "language": normalize_user_language(getattr(current_user, "language", DEFAULT_USER_LANGUAGE)),
                "language_label": user_language_label(getattr(current_user, "language", DEFAULT_USER_LANGUAGE)),
                "display_name": user_display_name(current_user.first_name, current_user.last_initial, current_user.username),
                "role": str(current_user.role),
                "home_folder": normalize_folder_path(str(current_user.home_folder or "")),
                "daily_folder": daily_folder,
                "app_onboarding_seen_v1": bool(onboarding_profile.get("app_onboarding_seen_v1")),
                "app_onboarding_enabled": bool(onboarding_profile.get("app_onboarding_enabled")),
                "sms_enabled": bool(sms_profile.get("sms_enabled")),
                "sms_phone_country_code": str(sms_profile.get("sms_phone_country_code") or ""),
                "sms_phone_number": str(sms_profile.get("sms_phone_number") or ""),
                "sms_phone_e164": str(sms_profile.get("sms_phone_e164") or ""),
                "sms_setup_prompted": bool(sms_profile.get("sms_setup_prompted")),
                "sms_phone_verified": bool(sms_profile.get("sms_phone_verified")),
            },
        }
    )


@app.route("/api/me/profile", methods=["GET", "POST"])
@login_required
def api_me_profile():
    if request.method == "GET":
        profile = _load_user_sms_profile(int(current_user.id))
        profile.update(_load_user_onboarding_profile(int(current_user.id)))
        profile["language"] = normalize_user_language(getattr(current_user, "language", DEFAULT_USER_LANGUAGE))
        profile["language_label"] = user_language_label(profile["language"])
        profile["sms_onboarding_required"] = (
            SMS_ONBOARDING_ENABLED
            and str(current_user.role or "").lower() != "admin"
            and not bool(profile.get("sms_setup_prompted"))
        )
        return jsonify({"ok": True, "profile": profile})

    body = request.get_json(silent=True) or {}
    language_present = "language" in body
    language = normalize_user_language(body.get("language")) if language_present else normalize_user_language(getattr(current_user, "language", DEFAULT_USER_LANGUAGE))
    sms_present = any(key in body for key in ("sms_enabled", "sms_phone_country_code", "sms_phone_number"))
    if language_present and not sms_present:
        with closing(get_conn()) as conn:
            conn.execute(
                "UPDATE users SET language=? WHERE id=?",
                (language, int(current_user.id)),
            )
            conn.commit()
        try:
            current_user.language = language
        except Exception:
            pass
        profile = _load_user_sms_profile(int(current_user.id))
        profile.update(_load_user_onboarding_profile(int(current_user.id)))
        profile["language"] = language
        profile["language_label"] = user_language_label(language)
        log_activity(
            kind="user",
            action="profile-language-update",
            message=f"Sprog opdateret til {user_language_label(language)}",
            level="info",
            actor=str(current_user.username or ""),
            target=str(current_user.username or ""),
        )
        return jsonify({"ok": True, "profile": profile})

    sms_enabled = bool(parse_bool(body.get("sms_enabled")))
    try:
        country_code = _normalize_sms_country_code(
            body.get("sms_phone_country_code"),
            default=DEFAULT_SMS_COUNTRY_CODE,
            strict=True,
        )
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    phone_number = _normalize_sms_phone_number(body.get("sms_phone_number"))
    if phone_number and (len(phone_number) < 4 or len(phone_number) > 15):
        return jsonify({"ok": False, "error": "Telefonnummer skal være mellem 4 og 15 cifre"}), 400
    if sms_enabled and not phone_number:
        return jsonify({"ok": False, "error": "Angiv telefonnummer før SMS kan aktiveres"}), 400

    with closing(get_conn()) as conn:
        conn.execute(
            """
            UPDATE users
            SET sms_enabled=?,
                language=?,
                sms_phone_country_code=?,
                sms_phone_number=?,
                sms_setup_prompted=1,
                sms_phone_verified=?
            WHERE id=?
            """,
            (
                1 if sms_enabled else 0,
                language,
                country_code,
                phone_number,
                1 if sms_enabled else 0,
                int(current_user.id),
            ),
        )
        _clear_sms_verification_conn(conn, int(current_user.id))
        conn.commit()
    try:
        current_user.language = language
    except Exception:
        pass

    log_activity(
        kind="user",
        action="profile-update",
        message="SMS profil opdateret",
        level="info",
        actor=str(current_user.username or ""),
        target=str(current_user.username or ""),
    )
    profile = _load_user_sms_profile(int(current_user.id))
    profile["language"] = language
    profile["language_label"] = user_language_label(language)
    return jsonify({"ok": True, "profile": profile})


@app.route("/api/me/sms-onboarding/skip", methods=["POST"])
@login_required
def api_me_sms_onboarding_skip():
    with closing(get_conn()) as conn:
        conn.execute(
            """
            UPDATE users
            SET sms_setup_prompted=1,
                sms_enabled=0,
                sms_phone_verified=0
            WHERE id=?
            """,
            (int(current_user.id),),
        )
        _clear_sms_verification_conn(conn, int(current_user.id))
        conn.commit()

    return jsonify({"ok": True, "profile": _load_user_sms_profile(int(current_user.id))})


@app.route("/api/me/sms-onboarding/send-code", methods=["POST"])
@login_required
def api_me_sms_onboarding_send_code():
    body = request.get_json(silent=True) or {}
    try:
        country_code = _normalize_sms_country_code(
            body.get("sms_phone_country_code"),
            default=DEFAULT_SMS_COUNTRY_CODE,
            strict=True,
        )
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    phone_number = _normalize_sms_phone_number(body.get("sms_phone_number"))
    if len(phone_number) < 4 or len(phone_number) > 15:
        return jsonify({"ok": False, "error": "Telefonnummer skal være mellem 4 og 15 cifre"}), 400

    recipient_e164 = _sms_e164(country_code, phone_number)
    if not recipient_e164:
        return jsonify({"ok": False, "error": "Telefonnummer er ugyldigt"}), 400

    code = f"{secrets.randbelow(1_000_000):06d}"
    expires_at = (
        datetime.now(timezone.utc) + timedelta(seconds=SMS_VERIFICATION_TTL_SECONDS)
    ).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    with closing(get_conn()) as conn:
        conn.execute(
            """
            UPDATE users
            SET sms_verification_code_hash=?,
                sms_verification_expires_at=?,
                sms_verification_country_code=?,
                sms_verification_phone_number=?,
                sms_phone_verified=0
            WHERE id=?
            """,
            (
                _sms_verification_hash(int(current_user.id), code),
                expires_at,
                country_code,
                phone_number,
                int(current_user.id),
            ),
        )
        conn.commit()

    ok, error_text = _send_gateway_sms(
        message=f"Din Fjord3D SMS-kode er {code}. Koden udløber om 60 sekunder.",
        recipient_e164=recipient_e164,
    )
    if not ok:
        with closing(get_conn()) as conn:
            _clear_sms_verification_conn(conn, int(current_user.id))
            conn.commit()
        return jsonify({"ok": False, "error": error_text or "Kunne ikke sende SMS-kode"}), 400

    log_activity(
        kind="sms",
        action="verify-code-send",
        message="SMS verificeringskode sendt",
        level="info",
        actor=str(current_user.username or ""),
        target=_sms_gateway_msisdn(recipient_e164),
    )
    return jsonify(
        {
            "ok": True,
            "expires_in": SMS_VERIFICATION_TTL_SECONDS,
            "sms_phone_e164": recipient_e164,
        }
    )


@app.route("/api/me/sms-onboarding/verify", methods=["POST"])
@login_required
def api_me_sms_onboarding_verify():
    body = request.get_json(silent=True) or {}
    code = re.sub(r"\D", "", str(body.get("code") or ""))
    if len(code) != 6:
        return jsonify({"ok": False, "error": "Indtast den 6-cifrede kode"}), 400

    with closing(get_conn()) as conn:
        row = conn.execute(
            """
            SELECT
                sms_verification_code_hash,
                sms_verification_expires_at,
                sms_verification_country_code,
                sms_verification_phone_number
            FROM users
            WHERE id=?
            """,
            (int(current_user.id),),
        ).fetchone()
        if row is None:
            return jsonify({"ok": False, "error": "Brugeren findes ikke"}), 404

        expected_hash = str(row["sms_verification_code_hash"] or "").strip()
        expires_at = parse_iso_or_none(row["sms_verification_expires_at"])
        if not expected_hash or expires_at is None:
            return jsonify({"ok": False, "error": "Der er ingen aktiv SMS-kode"}), 400
        if expires_at < datetime.now(timezone.utc):
            _clear_sms_verification_conn(conn, int(current_user.id))
            conn.commit()
            return jsonify({"ok": False, "error": "SMS-koden er udløbet. Send en ny kode."}), 400
        if not secrets.compare_digest(expected_hash, _sms_verification_hash(int(current_user.id), code)):
            return jsonify({"ok": False, "error": "SMS-koden er forkert"}), 400

        country_code = _normalize_sms_country_code(
            row["sms_verification_country_code"],
            default=DEFAULT_SMS_COUNTRY_CODE,
            strict=False,
        )
        phone_number = _normalize_sms_phone_number(row["sms_verification_phone_number"])
        conn.execute(
            """
            UPDATE users
            SET sms_enabled=1,
                sms_phone_country_code=?,
                sms_phone_number=?,
                sms_setup_prompted=1,
                sms_phone_verified=1
            WHERE id=?
            """,
            (country_code, phone_number, int(current_user.id)),
        )
        _clear_sms_verification_conn(conn, int(current_user.id))
        conn.commit()

    log_activity(
        kind="user",
        action="sms-verified",
        message="SMS profil verificeret og aktiveret",
        level="info",
        actor=str(current_user.username or ""),
        target=str(current_user.username or ""),
    )
    return jsonify({"ok": True, "profile": _load_user_sms_profile(int(current_user.id))})


@app.route("/api/folders", methods=["GET"])
@login_required
def api_folders_list():
    items = list_accessible_folders(current_user)
    unseen_counts: dict[str, int] = {}
    if current_user.is_admin:
        with closing(get_conn()) as conn:
            unseen_counts = _unseen_folder_counts_for_user(conn, current_user)
    return jsonify({"ok": True, "items": items, "unseen_counts": unseen_counts})


@app.route("/api/folders/preview", methods=["GET"])
@login_required
def api_folder_preview():
    folder = normalize_folder_path(str(request.args.get("folder") or ""))

    if folder and not permission_allows(permission_for_user_folder(current_user, folder), "view"):
        return jsonify({"ok": False, "error": "Ingen adgang til mappe"}), 403

    with closing(get_conn()) as conn:
        rows = folder_preview_file_rows(conn, current_user, folder, FOLDER_PREVIEW_THUMB_LIMIT)

    # A folder tile needs small preview links, not complete model records.
    items = [dict(id=row["id"], filename=row["filename"], ext=row["ext"], mime_type=row["mime_type"],
                  external_title=row["external_title"],
                  thumb_url=_thumb_url_for_row(row, "api_file_thumb", file_id=row["id"]) if row["thumb_rel"] else "",
                  content_url=url_for("api_file_content", file_id=row["id"])) for row in rows]
    return jsonify({"ok": True, "folder": folder, "items": items})


@app.route("/api/folders", methods=["POST"])
@login_required
def api_folders_create():
    body = request.get_json(silent=True) or {}
    folder_raw = body.get("folder_path")
    parent_raw = body.get("parent")
    name_raw = body.get("name")

    try:
        if folder_raw:
            folder_path = normalize_folder_path(str(folder_raw))
        else:
            parent = normalize_folder_path(str(parent_raw or ""))
            name = normalize_folder_path(str(name_raw or ""))
            if not name:
                return jsonify({"ok": False, "error": "Mappenavn mangler"}), 400
            if "/" in name:
                return jsonify({"ok": False, "error": "Brug kun mappenavn i feltet 'name'"}), 400
            folder_path = f"{parent}/{name}" if parent else name

        if not folder_path:
            return jsonify({"ok": False, "error": "Ugyldig mappe"}), 400

        parent_path = normalize_folder_path(str(Path(folder_path).parent).replace("\\", "/"))
        if parent_path == ".":
            parent_path = ""

        if not permission_allows(permission_for_user_folder(current_user, parent_path), "manage"):
            return jsonify({"ok": False, "error": "Du har ikke rettighed til at oprette mappe her"}), 403
        if not current_user.is_admin and not user_daily_folder_allows_writes(current_user, parent_path):
            return jsonify({"ok": False, "error": "Mapper kan kun oprettes inde i en datomappe."}), 403

        _, abs_folder = folder_abs_path(folder_path)
        abs_folder.mkdir(parents=True, exist_ok=True)
        ensure_folder_record(folder_path, owner_user_id=int(current_user.id))
        log_activity(
            kind="folder",
            action="create",
            message="Mappe oprettet",
            level="info",
            folder_path=folder_path,
            target=folder_path,
            actor=str(current_user.username or ""),
        )

        return jsonify({"ok": True, "folder_path": folder_path})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Kunne ikke oprette mappe: {exc}"}), 500


def _status_file_ids(body: Any) -> Optional[list[int]]:
    ids = body.get("file_ids") if isinstance(body, dict) else None
    if not isinstance(ids, list) or len(ids) > 200 or any(type(i) is not int or not 0 < i < 2**63 for i in ids):
        return None
    return list(dict.fromkeys(ids))


def _slice_status_fields(row: sqlite3.Row) -> dict:
    return {"id": row["id"], "slice_status": row["slice_status"] or "none",
            "slice_job_id": row["slice_job_id"], "slice_error": row["slice_error"] or "",
            "slice_updated_at": row["slice_updated_at"] or ""}


@app.post("/api/files/status")
@login_required
def api_file_statuses():
    """Only update outstanding work in the client view, without starting more work."""
    body = request.get_json(silent=True) or {}
    ids = _status_file_ids(body)
    if ids is None:
        return jsonify(ok=False, error="Vælg højst 200 filer ad gangen"), 400
    try:
        folder = normalize_folder_path(str(body.get("folder") or ""))
    except ValueError:
        return jsonify(ok=False, error="Ugyldig mappe"), 400
    if folder and not permission_allows(permission_for_user_folder(current_user, folder), "view"):
        return jsonify(ok=False, error="Ingen adgang til mappe"), 403
    items = []
    if ids:
        with closing(get_conn()) as conn:
            placeholders = ",".join("?" for _ in ids)
            rows = conn.execute(f"""
                SELECT f.id, f.folder_path, f.thumb_status, f.thumb_error, f.thumb_rel,
                       f.thumb_updated_at, f.slice_status, f.slice_error, f.slice_job_id,
                       f.slice_updated_at, j.progress
                FROM files AS f LEFT JOIN slice_jobs AS j ON j.job_id=f.slice_job_id AND j.file_id=f.id
                WHERE f.id IN ({placeholders})
            """, ids).fetchall()
        for row in rows:
            if folder and row["folder_path"] != folder:
                continue
            if not user_can_access_file(current_user, row, "view"):
                continue
            thumb = _thumb_url_for_row(row, "api_file_thumb", file_id=row["id"]) if row["thumb_rel"] else ""
            items.append(dict(_slice_status_fields(row), thumb_status=row["thumb_status"] or "none",
                              thumb_url=thumb, thumb_error=row["thumb_error"] or "",
                              slice_progress=json.loads(row["progress"] or "{}")))
    jobs = list_zip_jobs_for_folder(folder) if folder and body.get("zip") else []
    return jsonify(ok=True, items=items, zip_jobs=jobs)


@app.route("/api/files", methods=["GET"])
@login_required
def api_files_list():
    folder = normalize_folder_path(str(request.args.get("folder") or ""))

    if _is_print_ready_project_files_folder_path(folder):
        return jsonify({"ok": True, "folder": folder, "items": [], "zip_jobs": []})

    if folder and not permission_allows(permission_for_user_folder(current_user, folder), "view"):
        return jsonify({"ok": False, "error": "Ingen adgang til mappe"}), 403

    recent = False
    with closing(get_conn()) as conn:
        if folder and current_user.is_admin and request.args.get("recent") == "1":
            recent = True
            rows = conn.execute(
                "SELECT * FROM files WHERE folder_path LIKE ? ESCAPE '\\' "
                "ORDER BY uploaded_at DESC, id DESC LIMIT 24",
                (f"{_sql_like_escape(folder)}/%",),
            ).fetchall()
            rows = [r for r in rows if not _is_print_ready_project_files_folder_path(r["folder_path"])]
        else:
            rows = conn.execute(
                "SELECT * FROM files WHERE folder_path=? ORDER BY uploaded_at DESC, id DESC",
                (folder,),
            ).fetchall()

        accessible_rows: list[sqlite3.Row] = []
        for row in rows:
            if user_can_access_file(current_user, row, "view"):
                accessible_rows.append(row)

        unseen_file_ids = _unseen_file_ids_for_rows(conn, current_user, accessible_rows)

    items: list[dict] = []
    for row, slice_output_row in _pair_visible_file_rows_with_slice_output(accessible_rows):
        file_id = int(row["id"] or 0)
        ext = str(row["ext"] or "").lower()
        thumb_status = str(row["thumb_status"] or "none").strip().lower()
        thumb_rel = str(row["thumb_rel"] or "").strip()
        if _supports_thumbnail_for_ext(ext) and thumb_status not in {"cancelled", "skipped"} and (not thumb_rel or thumb_status in {"queued", "error"}):
            try:
                enqueue_thumbnail(file_id)
            except Exception:
                pass
        items.append(
            serialize_file_row(
                row,
                slice_output_row=slice_output_row,
                is_new=file_id in unseen_file_ids,
            )
        )

    zip_jobs = [] if recent else list_zip_jobs_for_folder(folder)

    return jsonify({"ok": True, "folder": folder, "items": items, "zip_jobs": zip_jobs, "recent": recent})


def _sql_like_escape(value: str) -> str:
    return str(value or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@app.route("/api/files/search", methods=["GET"])
@login_required
def api_files_search():
    folder = normalize_folder_path(str(request.args.get("folder") or ""))
    query = str(request.args.get("q") or "").strip()
    if len(query) < 1:
        return jsonify({"ok": True, "folder": folder, "query": query, "items": []})

    if folder and not permission_allows(permission_for_user_folder(current_user, folder), "view"):
        return jsonify({"ok": False, "error": "Ingen adgang til mappe"}), 403

    try:
        requested_limit = int(str(request.args.get("limit") or "250"))
    except Exception:
        requested_limit = 250
    limit = max(1, min(1000, requested_limit))
    filename_only = str(request.args.get("filename_only") or "").strip().lower() in {"1", "true", "yes", "on"}
    pattern = f"%{_sql_like_escape(query.lower())}%"

    if filename_only:
        where = ["lower(COALESCE(filename,'')) LIKE ? ESCAPE '\\'"]
        params: list[Any] = [pattern]
    else:
        where = [
            """
            (
              lower(COALESCE(filename,'')) LIKE ? ESCAPE '\\'
              OR lower(COALESCE(rel_path,'')) LIKE ? ESCAPE '\\'
              OR lower(COALESCE(folder_path,'')) LIKE ? ESCAPE '\\'
              OR lower(COALESCE(external_title,'')) LIKE ? ESCAPE '\\'
              OR lower(COALESCE(external_source,'')) LIKE ? ESCAPE '\\'
              OR lower(COALESCE(model_link_title,'')) LIKE ? ESCAPE '\\'
              OR lower(COALESCE(model_link_source,'')) LIKE ? ESCAPE '\\'
              OR lower(COALESCE(model_link_url,'')) LIKE ? ESCAPE '\\'
            )
            """
        ]
        params = [pattern] * 8
    if folder:
        where.append("(folder_path=? OR folder_path LIKE ? ESCAPE '\\')")
        params.extend([folder, f"{_sql_like_escape(folder)}/%"])

    with closing(get_conn()) as conn:
        rows = conn.execute(
            f"""
            SELECT *
            FROM files
            WHERE {" AND ".join(where)}
            ORDER BY uploaded_at DESC, id DESC
            LIMIT ?
            """,
            (*params, limit),
        ).fetchall()

        accessible_rows: list[sqlite3.Row] = []
        for row in rows:
            if user_can_access_file(current_user, row, "view"):
                accessible_rows.append(row)

        unseen_file_ids = _unseen_file_ids_for_rows(conn, current_user, accessible_rows)

    items: list[dict] = []
    for row, slice_output_row in _pair_visible_file_rows_with_slice_output(accessible_rows):
        file_id = int(row["id"] or 0)
        ext = str(row["ext"] or "").lower()
        thumb_status = str(row["thumb_status"] or "none").strip().lower()
        thumb_rel = str(row["thumb_rel"] or "").strip()
        if _supports_thumbnail_for_ext(ext) and thumb_status not in {"cancelled", "skipped"} and (not thumb_rel or thumb_status in {"queued", "error"}):
            try:
                enqueue_thumbnail(file_id)
            except Exception:
                pass
        items.append(
            serialize_file_row(
                row,
                slice_output_row=slice_output_row,
                is_new=file_id in unseen_file_ids,
            )
        )

    return jsonify({"ok": True, "folder": folder, "query": query, "items": items, "limit": limit})


@app.route("/api/files/seen-batch", methods=["POST"])
@login_required
def api_files_seen_batch():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin kan markere filer som set"}), 403

    body = request.get_json(silent=True) or {}
    file_ids = _parse_positive_int_list(body.get("file_ids"))
    if not file_ids:
        return jsonify({"ok": True, "seen_ids": []})

    with closing(get_conn()) as conn:
        seen_ids = _mark_files_seen_for_user(conn, current_user, file_ids)
        conn.commit()

    return jsonify({"ok": True, "seen_ids": seen_ids})


@app.post("/api/files/seen-all")
@login_required
def api_files_seen_all():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin kan markere filer som set"}), 403

    body = request.get_json(silent=True)
    through_id = body.get("through_id") if isinstance(body, dict) else None
    if type(through_id) is not int or not 0 < through_id < 2**63:
        return jsonify({"ok": False, "error": "Ugyldigt fil-id"}), 400

    # IDs increase even when an upload has an older timestamp. Keep newer arrivals unread on retries.
    with closing(get_conn()) as conn:
        result = conn.execute(
            f"""
            INSERT INTO user_file_seen(user_id, file_id, seen_at)
            SELECT :user_id, f.id, :stamp
            {_UNSEEN_UPLOADS_SQL}
              AND f.id <= :through_id
            """,
            {**_unseen_upload_params(current_user), "stamp": now_iso(), "through_id": through_id},
        )
        conn.commit()
        return jsonify({"ok": True, "seen_count": result.rowcount})


@app.route("/api/files/unseen-summary", methods=["GET"])
@login_required
def api_files_unseen_summary():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin kan se nye uploads"}), 403

    try:
        requested_limit = int(str(request.args.get("limit") or "12"))
    except Exception:
        requested_limit = 12
    limit = max(1, min(100, requested_limit))
    try:
        requested_offset = int(str(request.args.get("offset") or "0"))
    except Exception:
        requested_offset = 0
    offset = max(0, requested_offset)

    with closing(get_conn()) as conn:
        conn.execute("BEGIN")
        summary = conn.execute(
            f"SELECT COUNT(*) AS total, COALESCE(MAX(f.id), 0) AS through_id {_UNSEEN_UPLOADS_SQL}",
            _unseen_upload_params(current_user),
        ).fetchone()
        total = summary["total"]
        rows = [] if request.args.get("count_only") == "1" else _unseen_file_rows_for_user(
            conn, current_user, limit=limit, offset=offset)

    items = [
        serialize_file_row(row, is_new=True)
        for row in rows
    ]
    next_offset = offset + len(items)

    return jsonify({
        "ok": True,
        "total": int(total),
        "through_id": summary["through_id"],
        "items": items,
        "limit": int(limit),
        "offset": int(offset),
        "next_offset": int(next_offset),
        "has_more": bool(next_offset < int(total)),
    })


@app.route("/api/files/<int:file_id>/content", methods=["GET"])
@login_required
def api_file_content(file_id: int):
    with closing(get_conn()) as conn:
        row = conn.execute("SELECT * FROM files WHERE id=?", (int(file_id),)).fetchone()

    if row is None:
        return jsonify({"ok": False, "error": "Filen findes ikke"}), 404
    if not user_can_access_file(current_user, row, "view"):
        return jsonify({"ok": False, "error": "Ingen adgang"}), 403
    external_url = _external_link_url_from_row(row)
    if external_url:
        return redirect(external_url)

    try:
        path = file_disk_path(row)
    except Exception:
        return jsonify({"ok": False, "error": "Ugyldig filsti"}), 400

    if not path.exists() or not path.is_file():
        return jsonify({"ok": False, "error": "Filen findes ikke på disk"}), 404

    mimetype = guess_mime(str(row["filename"] or ""), str(row["ext"] or ""))
    return send_file(path, mimetype=mimetype, as_attachment=False)


def _studio_plate_materials(path, plate, raw, machines, machine):
    """Resolve only the chosen plate's palette. Reject lossy substitutions."""
    error = slice_geometry.ProjectError
    materials = raw.get("filament_settings_id")
    colors = raw.get("filament_colour")
    volumes = raw.get("filament_volume_map", [])
    sizes = raw.get("filament_diameter_map", [])
    if not all(isinstance(v, list) for v in (materials, colors, volumes, sizes)) or not materials:
        raise error("3MF-projektet mangler filamentprofiler eller farver. Vælg materialer manuelt.")

    paint = {}
    mesh = slice_geometry.project_mesh(path, paint, plate)
    faces = set()
    for value in paint.values():
        slice_paint.convert(value, used=faces)
    if len(paint) < len(mesh.faces):
        faces.add(1)
    roles = {}
    for key in slice_materials.ROLES:
        value = str(raw.get(key, 0))
        if not re.fullmatch(r"[0-9]{1,3}", value):
            raise error("Ugyldig filamentfordeling i 3MF-projektet.")
        roles[key] = int(value)
    assigned = {n for n in roles.values() if n}
    if len(faces) > 1 and assigned:
        raise error("Pladen kombinerer malede flader og særskilte filamentopgaver. Brug Bambu Studio for at bevare begge.")
    if assigned:
        default = min(faces)
        roles = {k: v or default for k, v in roles.items()}
        used = sorted(set(roles.values()))
        if machine["model"] == "Bambu Lab H3C":
            # The primary nozzle drives the process preset and wall features.
            used.remove(roles["wall_filament"])
            used.insert(0, roles["wall_filament"])
    else:
        used = sorted(faces)
    if not used or len(used) > min(9, machine["capacity"]) or max(used) > len(materials):
        raise error("Pladens filamenter passer ikke til printeren eller projektets palette.")
    remap = {n: i for i, n in enumerate(used, 1)}
    if assigned:
        roles = {k: remap[n] for k, n in roles.items()}
        paint = {}
    else:
        roles = {}
        paint = {face: value for face, n in paint.items()
                 if (value := slice_paint.convert(n, palette=remap)) != 1}
        if len(paint) > 250000:
            raise error("Pladen har mere end 250.000 malede trekanter.")

    variants = {m["diameter"]: name for name, m in machines.items() if m["model"] == machine["model"]}
    rows = []
    for n in used:
        i = n - 1
        size = str(sizes[i]) if i < len(sizes) else machine["diameter"]
        variant = machines.get(variants.get(size))
        profile = materials[i]
        if not isinstance(profile, str) or not variant or profile not in variant["filaments"]:
            raise error(f"F{n} mangler en kompatibel filamentprofil. Importér profilen eller vælg materialet manuelt.")
        if i >= len(colors) or not isinstance(colors[i], str) or not re.fullmatch("#[0-9a-fA-F]{6}", colors[i]):
            raise error(f"F{n} har ingen gyldig filamentfarve.")
        flow = slice_materials.FLOW_IDS.get(str(volumes[i])) if i < len(volumes) else "standard"
        flows = variant.get("filament_flows", {}).get(profile, [])
        dual = len(variant.get("limits", [])) == 2
        sides = variant.get("filament_sides", {}).get(profile, 3)
        mask = (2 if rows else 1) if dual and len(used) > 1 else 3
        supported = variant.get("flows", [])
        if (not flow or (flows and flow not in flows) or not sides & mask or
                (supported and not any(flow in group and sides & mask & (1 << side)
                                       for side, group in enumerate(supported)))):
            raise error(f"F{n} passer ikke til den valgte dyse og flowtype.")
        if rows and size != rows[0]["diameter"] and not (variant.get("mixed") and machine.get("mixed")):
            raise error("Printeren understøtter ikke pladens kombination af dysestørrelser.")
        if rows and variant.get("limits") == [1] and flow != rows[0]["flow"]:
            raise error("Alle filamenter på den samme dyse skal bruge samme flowtype.")
        rows.append(dict(profile=profile, color=colors[i], diameter=size, flow=flow))
    return variants[rows[0]["diameter"]], rows, paint, roles


def _import_studio_project(path, plate=1, private=()):
    # Accept only references to installed presets and scalar process fields.
    # No uploaded machine commands, archive paths or action scripts.
    with zipfile.ZipFile(path) as archive:
        name = "Metadata/project_settings.config"
        if name not in archive.namelist() or archive.getinfo(name).file_size > 4_000_000:
            return {}
        raw = json.loads(archive.read(name))
    if not isinstance(raw, dict) or not isinstance(raw.get("printer_settings_id"), str):
        return {}
    machines = filament_profiles.extend(_slice_machine_catalog(_read_bambustudio_profiles()), private)
    printer = raw["printer_settings_id"]
    machine = machines.get(printer)
    if not machine:
        return {}
    printer, rows, paint, roles = _studio_plate_materials(path, plate, raw, machines, machine)
    changed_diameter = printer != raw["printer_settings_id"]
    machine = machines[printer]
    process = raw.get("print_settings_id")
    warning = ""
    if process not in machine["processes"]:
        process = machine["process"]
        warning = "Printprofilen blev ikke fundet. Kontrollér den valgte standardprofil."
    if changed_diameter:
        # Process values from a different nozzle can damage the result.
        warning = "Pladen bruger en anden dysestørrelse. Kontrollér den tilhørende standardprofil."
        raw = {}
    settings = {k: v for k, v in raw.items() if k in slicer_options.EDITABLE and k != "process_notes"
                and isinstance(v, (int, float, str, bool))}
    supplied = set(settings)
    slicer_options.web_settings(settings, {})
    overrides = {}
    for key, value in settings.items():
        native = slicer_options.OPTIONS.get(key, (key,))[0]
        if native not in supplied or native in slice_materials.ROLES:
            continue
        try:
            slicer_options.validate_overrides({key: value})
        except ValueError:
            continue
        overrides[key] = value
    return dict(printer=printer, process=process, rows=rows, paint=paint, roles=roles,
                settings=overrides, warning=warning)


_cut_lock = threading.BoundedSemaphore(1)


def _store_cut_parts(source, directory, keys):
    """Publish every output together. A failed cut never replaces a library file."""
    folder, destination = folder_abs_path(source["folder_path"])
    stem = Path(source["filename"]).stem.encode("utf-8")[:180].decode("utf-8", "ignore")
    labels = {"a": "A", "b": "B", "pins": "Dyvel"}
    created, records = [], []
    try:
        with closing(get_conn()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            current = conn.execute("SELECT * FROM files WHERE id=?", (source["id"],)).fetchone()
            if (not current or current["rel_path"] != source["rel_path"]
                    or current["uploaded_at"] != source["uploaded_at"]
                    or not user_can_access_file(current_user, current, "upload")):
                raise ValueError("Originalen er flyttet eller ændret. Åbn modellen igen.")
            for key in keys:
                label = labels.get(key)
                if label is None:
                    match = re.fullmatch(r"(part|pack)([0-9]{3})", key)
                    if not match:
                        raise ValueError("Ukendt del fra snitværktøjet.")
                    label = ("Del " if match[1] == "part" else "Plugs ") + match[2]
                name = _allocate_unique_move_filename(conn, folder, f"{stem} - {label}.stl", 0)
                path = destination / name
                with (directory / (key + ".stl")).open("rb") as src, path.open("xb") as dst:
                    created.append(path)
                    shutil.copyfileobj(src, dst)
                records.append(upsert_file_record(folder, name, path, current_user.username,
                                                  None, transaction=conn))
    except Exception:
        for path in created:
            path.unlink(missing_ok=True)
        raise
    for row in records:
        try:
            enqueue_thumbnail(row["id"])
        except Exception:
            app.logger.exception("Could not enqueue cut thumbnail")
    return [serialize_file_row(row) for row in records]


@app.post("/api/files/<int:file_id>/cut")
@login_required
def api_cut_model(file_id):
    if not current_user.is_admin:
        abort(403)
    if (request.content_length or 0) > 16384:
        abort(413)
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(ok=False, error="Kontrollér indstillingerne for snittet."), 400
    with closing(get_conn()) as conn:
        row = conn.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
    if not row or not user_can_access_file(current_user, row, "upload"):
        return jsonify(ok=False, error="Ingen adgang."), 403
    source = file_disk_path(row)
    if (not source.is_file() or source.suffix.lower() not in {".stl", ".3mf"}
            or source.name.lower().endswith(".gcode.3mf")):
        return jsonify(ok=False, error="Vælg en STL- eller 3MF-model."), 400
    if not _cut_lock.acquire(blocking=False):
        return jsonify(ok=False, error="Et andet snit er i gang. Prøv igen om lidt."), 409
    try:
        with tempfile.TemporaryDirectory(prefix="fjord-cut-") as workdir:
            worker = subprocess.run(
                [sys.executable, str(ROOT_DIR / "slice_cut.py"), str(source), workdir],
                input=json.dumps(body).encode(), capture_output=True, timeout=75,
                env={**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"})
            if worker.returncode:
                return jsonify(ok=False, error="Modellen kunne ikke skæres. Kontrollér filen og snittet."), 400
            result = json.loads(worker.stdout)
            if result.get("error"):
                return jsonify(ok=False, error=result["error"]), 400
            if body.get("action") in ("preview", "auto"):
                return jsonify(ok=True, **result)
            items = _store_cut_parts(row, Path(workdir), result["parts"])
            return jsonify(ok=True, items=items, **result)
    except subprocess.TimeoutExpired:
        return jsonify(ok=False, error="Snittet tog for lang tid. Prøv en enklere model."), 408
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    except Exception:
        app.logger.exception("Could not store cut model")
        return jsonify(ok=False, error="Kunne ikke gemme delene i mappen."), 500
    finally:
        _cut_lock.release()



@app.get("/api/files/<int:file_id>/slice-preview/<kind>")
@login_required
def api_slice_preview(file_id, kind):
    with closing(get_conn()) as conn:
        row = conn.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
    if not current_user.is_admin or row is None or not user_can_access_file(current_user, row, "view"):
        return jsonify(ok=False, error="Ingen adgang."), 403
    path = file_disk_path(row)
    if path.suffix.lower() != ".3mf":
        return jsonify(ok=False, error="Vælg en 3MF-fil."), 400
    try:
        if kind == "plates":
            groups = slice_geometry.plates(path)
            workspace = slice_project.manifest(path)
            if workspace and len(workspace) != len(groups):
                raise slice_geometry.ProjectError("Projektets plader passer ikke længere til modellerne.")
            if workspace:
                with closing(get_conn()) as conn:
                    printer_filaments.load_project_spools(conn, row, int(current_user.id), workspace)
            return jsonify(ok=True, workspace=workspace, plates=[dict(name=g["name"], count=len(g["members"]))
                                                                 for g in groups])
        plate = int(request.args.get("plate", 1))
        if kind == "project":
            with closing(get_conn()) as conn:
                private = filament_profiles.list_profiles(conn, int(current_user.id))
            return jsonify(ok=True, project=_import_studio_project(path, plate, private))
        if kind == "model":
            structure = []
            source_model = int(request.args["model"]) if "model" in request.args else None
            paint = {} if source_model is not None else None
            mesh = slice_geometry.project_mesh(path, plate=plate, structure=structure, paint=paint,
                                               source_model=source_model)
            if source_model is not None:
                structure = dict(structure=structure, paint=slice_project.local_paint(path, plate, paint, len(mesh.faces)))
            data = mesh.export(file_type="stl")
            response = send_file(io.BytesIO(data), mimetype="model/stl")
            # Keep large project structures out of HTTP headers.
            if request.args.get("structure") == "1":
                metadata = json.dumps(structure, separators=(",", ":")).encode()
                response = app.response_class(len(metadata).to_bytes(4, "little") + metadata + data,
                                              mimetype="application/octet-stream")
            return response
        if kind == "layers":
            with zipfile.ZipFile(path) as archive:
                info = archive.getinfo("Metadata/plate_1.gcode")
                if info.file_size > 128 * 1024 * 1024:
                    return jsonify(ok=False, error="Lagvisning understøtter op til 128 MB G-kode."), 413
                return send_file(io.BytesIO(archive.read(info)), mimetype="text/plain")
    except slice_geometry.ProjectError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    except Exception:
        return jsonify(ok=False, error="3MF-filen kunne ikke forhåndsvises."), 400
    return jsonify(ok=False, error="Ukendt visning."), 404


@app.route("/api/files/<int:file_id>/download", methods=["GET"])
@login_required
def api_file_download(file_id: int):
    with closing(get_conn()) as conn:
        row = conn.execute("SELECT * FROM files WHERE id=?", (int(file_id),)).fetchone()

    if row is None:
        return jsonify({"ok": False, "error": "Filen findes ikke"}), 404
    if not user_can_access_file(current_user, row, "view"):
        return jsonify({"ok": False, "error": "Ingen adgang"}), 403
    external_url = _external_link_url_from_row(row)
    if external_url:
        return redirect(external_url)

    try:
        path = file_disk_path(row)
    except Exception:
        return jsonify({"ok": False, "error": "Ugyldig filsti"}), 400

    if not path.exists() or not path.is_file():
        return jsonify({"ok": False, "error": "Filen findes ikke på disk"}), 404

    return send_file(path, as_attachment=True, download_name=str(row["filename"] or path.name))


@app.route("/api/files/download-selected", methods=["POST"])
@login_required
def api_files_download_selected():
    body = request.get_json(silent=True) or {}
    try:
        rows, folder_paths, file_ids = _selected_download_rows(
            current_user,
            body.get("file_ids"),
            body.get("folder_paths"),
        )
        if len(rows) == 1:
            row = rows[0]
            external_url = _external_link_url_from_row(row)
            try:
                path = file_disk_path(row)
            except Exception:
                path = None
            if path is not None and path.exists() and path.is_file():
                return send_file(path, as_attachment=True, download_name=str(row["filename"] or path.name))
            if external_url:
                shortcut_name = sanitize_filename(f"{Path(str(row['filename'] or 'link')).stem or 'link'}.url")
                return send_file(
                    io.BytesIO(f"[InternetShortcut]\nURL={external_url}\n".encode("utf-8")),
                    mimetype="application/octet-stream",
                    as_attachment=True,
                    download_name=shortcut_name,
                )
            raise FileNotFoundError("Filen findes ikke på disk")

        current_folder = normalize_folder_path(str(body.get("current_folder") or ""))
        zip_bytes = build_selected_files_zip(rows, base_folder=current_folder)
        return send_file(
            io.BytesIO(zip_bytes),
            mimetype="application/zip",
            as_attachment=True,
            download_name=_selected_download_zip_name(folder_paths, file_ids, rows),
        )
    except PermissionError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 403
    except FileNotFoundError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Kunne ikke downloade valgte filer: {exc}"}), 500


@app.route("/api/files/<int:file_id>/slice-outputs", methods=["GET"])
@login_required
def api_file_slice_outputs(file_id: int):
    with closing(get_conn()) as conn:
        source_row = conn.execute("SELECT * FROM files WHERE id=?", (int(file_id),)).fetchone()
        if source_row is None:
            return jsonify({"ok": False, "error": "Filen findes ikke"}), 404

        if not user_can_access_file(current_user, source_row, "view"):
            return jsonify({"ok": False, "error": "Ingen adgang"}), 403

        folder_path = normalize_folder_path(str(source_row["folder_path"] or ""))
        rows = conn.execute(
            "SELECT * FROM files WHERE folder_path=? ORDER BY uploaded_at DESC, id DESC",
            (folder_path,),
        ).fetchall()

    candidate_rows: list[sqlite3.Row] = []
    source_id = int(source_row["id"] or 0)
    for row in rows:
        file_id_i = int(row["id"] or 0)
        if file_id_i and file_id_i == source_id:
            continue
        if not user_can_access_file(current_user, row, "view"):
            continue
        candidate_rows.append(row)

    output_rows = _slice_output_rows_for_source_row(source_row, candidate_rows)
    items: list[dict[str, Any]] = []
    for row in output_rows:
        item = _serialize_slice_output_row(row)
        item["can_delete"] = bool(user_can_access_file(current_user, row, "manage"))
        items.append(item)

    return jsonify({
        "ok": True,
        "source_id": int(source_row["id"] or 0),
        "items": items,
    })


@app.route("/api/files/<int:file_id>/slice-result", methods=["GET"])
@login_required
def api_file_slice_result(file_id: int):
    with closing(get_conn()) as conn:
        source_row = conn.execute("""
            SELECT f.id, f.filename, f.folder_path, f.ext, f.slice_status, f.slice_job_id,
                   f.slice_error, f.slice_updated_at, j.progress, j.attempts, j.result_id
            FROM files AS f LEFT JOIN slice_jobs AS j ON j.job_id=f.slice_job_id AND j.file_id=f.id
            WHERE f.id=?
        """, (file_id,)).fetchone()
        if source_row is None:
            return jsonify(ok=False, error="Filen findes ikke"), 404
        if not user_can_access_file(current_user, source_row, "view"):
            return jsonify(ok=False, error="Ingen adgang"), 403

        source = _slice_status_fields(source_row)
        if source["slice_status"] != "ready":
            progress = json.loads(source_row["progress"] or "{}")
            if (source_row["attempts"] or 0) > 1:
                progress["resumed"] = True
            return jsonify(ok=True, source=source, progress=progress, item=None)

        # New jobs record the exact artifact. Only pre-migration results need
        # the filename matching fallback, and only after the job is complete.
        if source_row["attempts"] is not None:
            output_row = conn.execute("SELECT * FROM files WHERE id=?", (source_row["result_id"],)).fetchone()
        else:
            rows = conn.execute("SELECT * FROM files WHERE folder_path=?", (source_row["folder_path"],)).fetchall()
            outputs = _slice_output_rows_for_source_row(source_row, rows)
            output_row = outputs[0] if outputs else None

    item = None
    if output_row is not None and user_can_access_file(current_user, output_row, "view"):
        item = _serialize_slice_output_row(output_row)
        item["summary"] = _extract_gcode_summary_from_row(output_row)
        item["can_delete"] = bool(user_can_access_file(current_user, output_row, "manage"))
    return jsonify(ok=True, source=source, item=item)


@app.route("/api/files/<int:file_id>/thumb", methods=["GET"])
@login_required
def api_file_thumb(file_id: int):
    with closing(get_conn()) as conn:
        row = conn.execute("SELECT * FROM files WHERE id=?", (int(file_id),)).fetchone()

    if row is None:
        return jsonify({"ok": False, "error": "Filen findes ikke"}), 404
    if not user_can_access_file(current_user, row, "view"):
        return jsonify({"ok": False, "error": "Ingen adgang"}), 403

    thumb_path = file_thumb_path(row)
    if thumb_path is None or not thumb_path.exists() or not thumb_path.is_file():
        return jsonify({"ok": False, "error": "Thumbnail ikke klar endnu"}), 404

    return _send_thumb_response_cached(thumb_path)


@app.route("/api/files/thumbnails/cancel", methods=["POST"])
@login_required
def api_files_thumbnails_cancel():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    body = request.get_json(silent=True) or {}
    file_ids = _normalize_positive_ids(body.get("file_ids"))
    if not file_ids:
        return jsonify({"ok": False, "error": "file_ids skal være en liste med mindst én fil"}), 400

    placeholders = ",".join("?" for _ in file_ids)
    with closing(get_conn()) as conn:
        rows = conn.execute(
            f"SELECT * FROM files WHERE id IN ({placeholders})",
            tuple(file_ids),
        ).fetchall()

    row_by_id: dict[int, sqlite3.Row] = {int(row["id"]): row for row in rows}
    for row in rows:
        if not user_can_access_file(current_user, row, "upload"):
            return jsonify({"ok": False, "error": "Ingen rettighed til at annullere en eller flere thumbnails"}), 403

    cancelled_ids: list[int] = []
    queued_cancelled = 0
    processing_cancelled = 0
    already_cancelled = 0
    actor = str(current_user.username or "system")

    for fid in file_ids:
        row = row_by_id.get(int(fid))
        if row is None:
            continue

        ext = str(row["ext"] or "").lower()
        if not _supports_thumbnail_for_ext(ext):
            continue

        thumb_status = str(row["thumb_status"] or "none").strip().lower()
        if thumb_status == "cancelled":
            already_cancelled += 1
            continue
        if thumb_status not in {"queued", "processing"}:
            continue

        if thumb_status == "processing":
            processing_cancelled += 1
        else:
            queued_cancelled += 1

        _thumbnail_cancel_mark(int(fid))
        _set_file_thumbnail_state(
            int(fid),
            "cancelled",
            thumb_rel=str(row["thumb_rel"] or "").strip(),
            error="",
            actor=actor,
        )
        cancelled_ids.append(int(fid))

    return jsonify(
        {
            "ok": True,
            "cancelled": len(cancelled_ids),
            "queued_cancelled": queued_cancelled,
            "processing_cancelled": processing_cancelled,
            "already_cancelled": already_cancelled,
            "ids": cancelled_ids,
        }
    )


@app.route("/api/files/external-link", methods=["POST"])
@login_required
def api_files_external_link_create():
    body = request.get_json(silent=True) or {}
    folder = normalize_folder_path(str(body.get("folder_path") or ""))
    raw_url = str(body.get("url") or "").strip()

    if not folder:
        return jsonify({"ok": False, "error": "Vælg en mappe først."}), 400
    if _is_print_ready_project_files_folder_path(folder):
        return jsonify({"ok": False, "error": "Link kan ikke oprettes i projektfil-mappen."}), 400
    if not raw_url:
        return jsonify({"ok": False, "error": "Indsæt et link først."}), 400

    if not permission_allows(permission_for_user_folder(current_user, folder), "upload"):
        return jsonify({"ok": False, "error": "Ingen adgang til at oprette link her."}), 403
    if not folder_allows_upload_target(folder, allow_users_subfolders=current_user.is_admin):
        return jsonify({"ok": False, "error": "Link kan kun oprettes inde i en datomappe."}), 403

    clean_url = _clean_http_url(raw_url)
    if not clean_url:
        return jsonify({"ok": False, "error": "Indsæt et gyldigt http/https-link."}), 400

    try:
        preview = external_link_preview_from_url(clean_url)
    except Exception:
        preview = generic_external_link_preview_from_url(clean_url)
    if not isinstance(preview, dict):
        preview = {}

    source = str(preview.get("source_label") or preview.get("source") or "Link").strip() or "Link"
    title = str(preview.get("title") or clean_url).strip() or clean_url
    cover_url = str(preview.get("cover_url") or "").strip()

    preview["url"] = clean_url
    preview["source_label"] = source
    preview["title"] = title

    try:
        payload_json = json.dumps(preview, ensure_ascii=False)
    except Exception:
        payload_json = ""

    preferred_name = sanitize_filename(f"{title}.url") or "link.url"
    filename = allocate_unique_record_filename(folder, preferred_name)
    rel_path = upload_relative_path(folder, filename)
    now = now_iso()
    actor = str(current_user.username or "")

    ensure_folder_record(folder, owner_user_id=int(current_user.id))
    with closing(get_conn()) as conn:
        conn.execute(
            """
            INSERT INTO files(
                folder_path, rel_path, filename, ext, mime_type, file_size,
                uploaded_by, uploaded_at, note, quantity,
                slice_status, slice_error, slice_updated_at, upload_client_id,
                thumb_rel, thumb_status, thumb_error, thumb_updated_at,
                external_url, external_source, external_title, external_cover_url, external_payload_json,
                model_link_url, model_link_source, model_link_title
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '', 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', '')
            """,
            (
                folder,
                rel_path,
                filename,
                ".url",
                "text/uri-list",
                0,
                actor,
                now,
                "none",
                "",
                now,
                None,
                "",
                "none",
                "",
                now,
                clean_url,
                source[:120],
                title[:240],
                cover_url[:1000],
                payload_json,
            ),
        )
        row = conn.execute("SELECT * FROM files WHERE rel_path=?", (rel_path,)).fetchone()
        conn.commit()

    if row is None:
        return jsonify({"ok": False, "error": "Kunne ikke gemme linket."}), 500

    try:
        log_activity(
            kind="upload",
            action="external-link-created",
            message="Eksternt link oprettet som objekt",
            level="info",
            folder_path=folder,
            target=str(row["filename"] or title),
            actor=actor,
            file_id=int(row["id"]),
        )
    except Exception:
        pass

    return jsonify({"ok": True, "item": serialize_file_row(row)})


@app.route("/api/files/<int:file_id>/model-link", methods=["PATCH"])
@login_required
def api_file_model_link(file_id: int):
    body = request.get_json(silent=True) or {}
    raw_url = str(body.get("url") or "").strip()

    with closing(get_conn()) as conn:
        row = conn.execute("SELECT * FROM files WHERE id=?", (int(file_id),)).fetchone()
        if row is None:
            return jsonify({"ok": False, "error": "Filen findes ikke"}), 404
        if not user_can_access_file(current_user, row, "upload"):
            return jsonify({"ok": False, "error": "Ingen rettighed til at opdatere filen"}), 403
        if _external_link_url_from_row(row):
            return jsonify({"ok": False, "error": "Model-link kan kun tilføjes på uploadede filer."}), 400

    if not raw_url:
        with closing(get_conn()) as conn:
            conn.execute(
                """
                UPDATE files
                SET
                    model_link_url='',
                    model_link_source='',
                    model_link_title='',
                    external_cover_url='',
                    external_payload_json=''
                WHERE id=?
                """,
                (int(file_id),),
            )
            row = conn.execute("SELECT * FROM files WHERE id=?", (int(file_id),)).fetchone()
            conn.commit()
        return jsonify({"ok": True, "item": serialize_file_row(row) if row is not None else None})

    clean_url = _clean_http_url(raw_url)
    if not clean_url:
        return jsonify({"ok": False, "error": "Indsæt et gyldigt http/https-link."}), 400

    try:
        preview = external_link_preview_from_url(clean_url)
    except Exception:
        preview = generic_external_link_preview_from_url(clean_url)
    if not isinstance(preview, dict):
        preview = {}

    source = str(preview.get("source_label") or preview.get("source") or "Link").strip() or "Link"
    title = str(preview.get("title") or clean_url).strip() or clean_url
    cover_url = str(preview.get("cover_url") or "").strip()
    preview["url"] = clean_url
    preview["source_label"] = source
    preview["title"] = title
    try:
        payload_json = json.dumps(preview, ensure_ascii=False)
    except Exception:
        payload_json = ""

    with closing(get_conn()) as conn:
        conn.execute(
            """
            UPDATE files
            SET
                model_link_url=?,
                model_link_source=?,
                model_link_title=?,
                external_cover_url=?,
                external_payload_json=?
            WHERE id=?
            """,
            (clean_url, source[:120], title[:240], cover_url[:1000], payload_json, int(file_id)),
        )
        row = conn.execute("SELECT * FROM files WHERE id=?", (int(file_id),)).fetchone()
        conn.commit()

    try:
        log_activity(
            kind="upload",
            action="file-model-link-saved",
            message="Model-link gemt på fil",
            level="info",
            folder_path=str(row["folder_path"] or "") if row is not None else "",
            target=str(row["filename"] or "") if row is not None else str(file_id),
            actor=str(current_user.username or ""),
            file_id=int(file_id),
        )
    except Exception:
        pass

    return jsonify({"ok": True, "item": serialize_file_row(row) if row is not None else None})


@app.route("/api/files/<int:file_id>/metadata", methods=["PATCH"])
@login_required
def api_file_metadata(file_id: int):
    body = request.get_json(silent=True) or {}
    note = str(body.get("note") or "").strip()
    has_print_fields = any(key in body for key in {"quantity", "scale_up_enabled", "scale_up_value", "scale_up_unit"})
    quantity = 1
    scale_up_enabled = 0
    scale_up_value = ""
    scale_up_unit = "%"
    if has_print_fields:
        try:
            quantity = int(body.get("quantity") or 1)
        except Exception:
            quantity = 1
        quantity = max(1, min(quantity, 1_000_000))
        try:
            scale_up_enabled, scale_up_value, scale_up_unit = normalize_scale_up_payload(body)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    with closing(get_conn()) as conn:
        row = conn.execute("SELECT * FROM files WHERE id=?", (int(file_id),)).fetchone()
        if row is None:
            return jsonify({"ok": False, "error": "Filen findes ikke"}), 404
        if not user_can_access_file(current_user, row, "upload"):
            return jsonify({"ok": False, "error": "Ingen rettighed til at opdatere metadata"}), 403

        if has_print_fields:
            conn.execute(
                """
                UPDATE files
                SET note=?, quantity=?, scale_up_enabled=?, scale_up_value=?, scale_up_unit=?
                WHERE id=?
                """,
                (note, quantity, scale_up_enabled, scale_up_value, scale_up_unit, int(file_id)),
            )
        else:
            conn.execute("UPDATE files SET note=? WHERE id=?", (note, int(file_id)))
        conn.commit()

    return jsonify({"ok": True})


@app.route("/api/files/metadata-batch", methods=["POST"])
@login_required
def api_file_metadata_batch():
    body = request.get_json(silent=True) or {}
    raw_items = body.get("items")
    if not isinstance(raw_items, list):
        return jsonify({"ok": False, "error": "items skal være en liste"}), 400

    updated_ids: list[int] = []
    with closing(get_conn()) as conn:
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            try:
                file_id = int(item.get("file_id") or 0)
            except Exception:
                continue
            if file_id <= 0:
                continue

            row = conn.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
            if row is None:
                continue
            if not user_can_access_file(current_user, row, "upload"):
                continue

            note = str(item.get("note") or "").strip()
            has_print_fields = any(key in item for key in {"quantity", "scale_up_enabled", "scale_up_value", "scale_up_unit"})
            if has_print_fields:
                try:
                    quantity = int(item.get("quantity") or 1)
                except Exception:
                    quantity = 1
                quantity = max(1, min(quantity, 1_000_000))
                try:
                    scale_up_enabled, scale_up_value, scale_up_unit = normalize_scale_up_payload(item)
                except ValueError:
                    continue

                conn.execute(
                    """
                    UPDATE files
                    SET note=?, quantity=?, scale_up_enabled=?, scale_up_value=?, scale_up_unit=?
                    WHERE id=?
                    """,
                    (note, quantity, scale_up_enabled, scale_up_value, scale_up_unit, file_id),
                )
            else:
                conn.execute("UPDATE files SET note=? WHERE id=?", (note, file_id))
            updated_ids.append(file_id)

        conn.commit()

    return jsonify({"ok": True, "updated": len(updated_ids), "ids": updated_ids})


@app.route("/api/slice/profiles", methods=["GET"])
@login_required
def api_slice_profiles():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    data = _read_bambustudio_profiles()
    printer_bed_map = _load_slicer_printer_bed_map()
    last_selection = _load_user_slice_selection(int(current_user.id))
    with closing(get_conn()) as conn:
        private = filament_profiles.list_profiles(conn, int(current_user.id))
    filament_info = {}
    machines = filament_profiles.extend(_slice_machine_catalog(data, filament_info), private)
    return jsonify(
        {
            "ok": True,
            "profiles": {
                "printers": data.get("printers", []),
                "machines": machines,
                "filament_info": filament_info,
                "print_profiles": data.get("print_profiles", []),
                "filament_profiles": data.get("filament_profiles", []) + [p["name"] for p in private],
                "private_filaments": private,
                "printer_beds": data.get("printer_beds", {}),
                "printer_bed_map": printer_bed_map,
            },
            "source": str(data.get("source") or ""),
            "config_path": str(data.get("config_path") or ""),
            "profile_root": str(data.get("profile_root") or ""),
            "parse_error": str(data.get("parse_error") or ""),
            "last_selection": last_selection,
        }
    )


@app.route("/api/slice/process-settings", methods=["GET"])
@login_required
def api_slice_process_settings():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    printer_profile = str(request.args.get("printer_profile") or "").strip()[:200]
    print_profile = str(request.args.get("print_profile") or "").strip()[:200]
    filament_profile = str(request.args.get("filament_profile") or "").strip()[:200]

    try:
        executable = _resolve_bambustudio_executable()
        defaults, options = _bundled_process_catalog(executable)
        # web_settings replaces or removes keys for each response.
        catalog_settings, catalog_options = dict(defaults), dict(options)
        machine_json, process_json, _filament_json = _resolve_selected_profile_jsons(
            executable,
            printer_profile,
            print_profile,
            filament_profile,
            prefer_uploaded=False,
        )
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Kunne ikke finde process-profil: {exc}"}), 500

    if not process_json:
        slicer_options.web_settings(catalog_settings, catalog_options)
        compact_catalog_options: dict[str, list[Any]] = {}
        for key, options in catalog_options.items():
            if key not in catalog_settings:
                continue
            if not isinstance(options, list):
                continue
            deduped = _dedupe_process_setting_scalars(options, max_items=64)
            if len(deduped) > 1:
                compact_catalog_options[key] = deduped

        return jsonify({
            "ok": True,
            "settings": catalog_settings,
            "setting_options": compact_catalog_options,
            "process_profile": "",
            "process_path": "",
            "inherits_chain": [],
            "catalog_settings_count": len(catalog_settings),
            "resolved_settings_count": 0,
            "studio_version": slicer_options.STUDIO["version"],
            "registry": slicer_options.registry_fields(),
        })

    settings, setting_options, inherits_chain = _resolve_effective_process_profile_settings(
        executable,
        process_json,
        machine_json=machine_json,
    )

    # Some machine-compatibility filters can resolve to a tiny variant profile
    # with only a couple of keys. If that happens, retry with explicit process
    # profile lookup without strict machine filtering.
    if len(settings) <= 2 and print_profile:
        fallback_process_json = ""
        for profile_dir in _candidate_process_profile_dirs(executable):
            candidate = _pick_profile_json(
                profile_dir,
                print_profile,
                fallback_first=False,
                machine_profile_json="",
            )
            if candidate:
                fallback_process_json = candidate
                break

        if fallback_process_json:
            try:
                same_profile = Path(fallback_process_json).resolve() == Path(process_json).resolve()
            except Exception:
                same_profile = str(fallback_process_json) == str(process_json)

            if not same_profile:
                fb_settings, fb_options, fb_chain = _resolve_effective_process_profile_settings(
                    executable,
                    fallback_process_json,
                    machine_json="",
                )
                if len(fb_settings) > len(settings):
                    process_json = fallback_process_json
                    settings = fb_settings
                    setting_options = fb_options
                    inherits_chain = fb_chain

    merged_settings: dict[str, Any] = {}
    # Do not present samples from unrelated machines as the active defaults.
    merged_settings.update({k: v for k, v in catalog_settings.items() if k not in slicer_options.REGISTRY})
    merged_settings.update(settings)

    merged_options_raw: dict[str, list[Any]] = {}
    for key, options in catalog_options.items():
        if not isinstance(options, list):
            continue
        merged_options_raw[key] = _dedupe_process_setting_scalars(options, max_items=64)

    for key, options in setting_options.items():
        if not isinstance(options, list):
            continue
        existing = merged_options_raw.get(key, [])
        merged_options_raw[key] = _dedupe_process_setting_scalars([*existing, *options], max_items=64)

    slicer_options.web_settings(merged_settings, merged_options_raw)
    for key, value in merged_settings.items():
        existing = merged_options_raw.get(key, [])
        merged_options_raw[key] = _dedupe_process_setting_scalars([value, *existing], max_items=64)

    # Keep dropdown payload compact while preserving meaningful options.
    compact_options: dict[str, list[Any]] = {}
    for key, options in merged_options_raw.items():
        if key not in merged_settings:
            continue
        if not isinstance(options, list):
            continue
        deduped = _dedupe_process_setting_scalars(options, max_items=64)
        if len(deduped) > 1:
            compact_options[key] = deduped

    return jsonify(
        {
            "ok": True,
            "studio_version": slicer_options.STUDIO["version"],
            "registry": slicer_options.registry_fields(),
            "settings": merged_settings,
            "setting_options": compact_options,
            "process_profile": Path(process_json).stem,
            "process_path": process_json,
            "inherits_chain": inherits_chain,
            "catalog_settings_count": len(catalog_settings),
            "resolved_settings_count": len(settings),
        }
    )


def _studio_bed_models():
    """Only serve meshes named by installed Studio machine models."""
    root = _find_bambu_profile_root(_resolve_bambustudio_executable())
    beds = {}
    if not root:
        return beds
    for path in (Path(root) / "machine").glob("*.json"):
        config = _read_profile_json_payload(path) or {}
        name, filename = config.get("name"), config.get("bed_model")
        if (config.get("type") != "machine_model" or not name or not isinstance(filename, str)
                or not re.fullmatch(r"[\w .-]+\.(?:stl|obj)", filename, re.I)):
            continue
        mesh = Path(root) / filename
        if mesh.is_file() and not mesh.is_symlink():
            beds.setdefault(mesh, []).append(name)
    return beds


@app.get("/api/slicer/plates/<name>")
@login_required
def api_studio_bed(name):
    if not current_user.is_admin:
        abort(403)
    for mesh in _studio_bed_models():
        if mesh.name == name:
            return send_file(mesh, mimetype="model/stl" if mesh.suffix.lower() == ".stl" else "model/obj",
                             max_age=86400)
    abort(404)


@app.route("/api/slicer/plates", methods=["GET"])
@login_required
def api_slicer_plates():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    items: list[dict[str, Any]] = []
    try:
        for mesh, models in _studio_bed_models().items():
            items.append(dict(name=mesh.name, stem=mesh.stem, ext=mesh.suffix.lower(),
                              models=models, size=mesh.stat().st_size,
                              url=url_for("api_studio_bed", name=mesh.name, v=mesh.stat().st_mtime_ns)))
        if SLICER_PLATE_ASSET_DIR.exists():
            for path in sorted(SLICER_PLATE_ASSET_DIR.iterdir(), key=lambda p: p.name.lower()):
                if not path.is_file():
                    continue
                name = path.name
                ext = path.suffix.lower()
                if (ext not in SLICER_PLATE_ASSET_ALLOWED_EXTS or name.lower() == "bbl-3dp-hotend.stl"
                        or any(item["name"] == name for item in items)):
                    continue
                rel = f"slicer-plates/{name}"
                items.append(
                    {
                        "name": name,
                        "stem": path.stem,
                        "ext": ext,
                        "size": int(path.stat().st_size),
                        "updated_at": datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
                        "url": url_for("static", filename=rel),
                    }
                )
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Kunne ikke læse slicer plate assets: {exc}"}), 500

    return jsonify({"ok": True, "items": items})


@app.route("/api/files/<int:file_id>/slice/debug", methods=["GET"])
@login_required
def api_file_slice_debug(file_id: int):
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin kan se slice debug"}), 403

    with closing(get_conn()) as conn:
        row = conn.execute("SELECT * FROM files WHERE id=?", (int(file_id),)).fetchone()

    if row is None:
        return jsonify({"ok": False, "error": "Filen findes ikke"}), 404
    if not user_can_access_file(current_user, row, "upload"):
        return jsonify({"ok": False, "error": "Ingen rettighed til at se slice debug"}), 403

    return jsonify({"ok": True, "debug": _latest_slice_debug_record_for_file(int(file_id), row)})


@app.route("/api/files/<int:file_id>/slice", methods=["POST"])
@login_required
def api_file_slice(file_id: int):
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin kan starte slicing"}), 403
    if SLICING_DISABLED:
        return jsonify({"ok": False, "error": "Slicing er midlertidigt slået fra"}), 503

    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(ok=False, error="Forventede et JSON-objekt"), 400
    try:
        slicer_options.validate_overrides(body.get("process_overrides", {}))
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    for field, normalize in (
        ("support_type", _normalize_slice_support_type),
        ("support_style", _normalize_slice_support_style),
        ("nozzle_left_flow", _normalize_slice_nozzle_flow),
        ("nozzle_right_flow", _normalize_slice_nozzle_flow),
        ("nozzle_left_diameter", _normalize_slice_nozzle_diameter),
        ("nozzle_right_diameter", _normalize_slice_nozzle_diameter),
        ("print_nozzle", _normalize_slice_print_nozzle),
    ):
        if body.get(field) not in (None, "") and not normalize(body[field]):
            return jsonify(ok=False, error=f"Ugyldigt valg for {field}"), 400
    if str(body.get("support_mode", "auto")).lower() not in {"auto", "on", "off"}:
        return jsonify(ok=False, error="Ugyldig support_mode"), 400
    # Fast slice is deprecated in UI; always run the full slice flow.
    fast_slice = False
    printer_profile = str(body.get("printer_profile") or "").strip()[:200]
    print_profile = str(body.get("print_profile") or "").strip()[:200]
    filament_profile = str(body.get("filament_profile") or "").strip()[:200]
    support_mode = _normalize_slice_support_mode(body.get("support_mode"))
    support_type = _normalize_slice_support_type(body.get("support_type"))
    support_style = _normalize_slice_support_style(body.get("support_style"))
    nozzle_left_diameter = _normalize_slice_nozzle_diameter(body.get("nozzle_left_diameter"))
    nozzle_right_diameter = _normalize_slice_nozzle_diameter(body.get("nozzle_right_diameter"))
    nozzle_left_flow = _normalize_slice_nozzle_flow(body.get("nozzle_left_flow"))
    nozzle_right_flow = _normalize_slice_nozzle_flow(body.get("nozzle_right_flow"))
    print_nozzle = _normalize_slice_print_nozzle(body.get("print_nozzle"))
    if support_mode == "off":
        support_type = ""
        support_style = ""
    rotation_x_degrees = _normalize_rotation_degrees(body.get("rotation_x_degrees"))
    rotation_y_degrees = _normalize_rotation_degrees(body.get("rotation_y_degrees"))
    rotation_z_degrees = _normalize_rotation_degrees(body.get("rotation_z_degrees"))
    # Lift in Z is disabled to ensure rotated models stay valid for slicing.
    lift_z_mm = 0.0
    bed_width_mm = _normalize_bed_size_mm(body.get("bed_width_mm"))
    bed_depth_mm = _normalize_bed_size_mm(body.get("bed_depth_mm"))
    process_overrides = _normalize_slice_process_overrides(body.get("process_overrides"))
    selected_type = support_type or process_overrides.get("support_type")
    selected_style = support_style or process_overrides.get("support_style")
    if selected_type and selected_style and selected_style != "default":
        if selected_type.startswith("tree") != selected_style.startswith("tree_"):
            return jsonify(ok=False, error="support_style passer ikke til support_type"), 400

    if fast_slice:
        printer_profile = ""
        print_profile = ""
        filament_profile = ""
        support_mode = "auto"
        support_type = ""
        support_style = ""
        nozzle_left_diameter = ""
        nozzle_right_diameter = ""
        nozzle_left_flow = ""
        nozzle_right_flow = ""
        print_nozzle = ""
        rotation_x_degrees = 0.0
        rotation_y_degrees = 0.0
        rotation_z_degrees = 0.0
        bed_width_mm = 0.0
        bed_depth_mm = 0.0
        process_overrides = {}
    elif not _slice_printer_uses_dual_nozzle(f"{printer_profile} {print_profile}"):
        nozzle_right_diameter = ""
        nozzle_right_flow = ""
        print_nozzle = ""
        process_overrides.pop("print_extruder_id", None)
        process_overrides.pop("printer_extruder_id", None)
    if print_nozzle:
        process_overrides = _apply_slice_print_nozzle_mapping_overrides(process_overrides, print_nozzle)

    with closing(get_conn()) as conn:
        row = conn.execute("SELECT * FROM files WHERE id=?", (int(file_id),)).fetchone()

    if row is None:
        return jsonify({"ok": False, "error": "Filen findes ikke"}), 404
    if not user_can_access_file(current_user, row, "upload"):
        return jsonify({"ok": False, "error": "Ingen rettighed til at slice filen"}), 403

    ext = _effective_file_ext(row["ext"], row["filename"])
    if not _supports_slicing_for_ext(ext) or str(row["filename"]).lower().endswith(".gcode.3mf"):
        return jsonify(ok=False, error="Vælg en STL-fil eller et 3MF-projekt."), 400

    status_now = str(row["slice_status"] or "none").strip().lower() or "none"
    if status_now in {"queued", "processing", "publishing"}:
        return jsonify(ok=True, queued=True, already_running=True, job_id=row["slice_job_id"])

    with closing(get_conn()) as conn:
        private = filament_profiles.snapshot(conn, int(current_user.id), filament_profile, body.get("plate"))
    primary = private.get(filament_profile)
    if primary and printer_profile not in primary["compatible_printers"]:
        return jsonify(ok=False, error="Din filamentprofil passer ikke til denne printer og dysestørrelse."), 400
    color = body.get("filament_color", "") if body.get("plate") is None else ""
    if primary and not color and body.get("plate") is None:
        color = filament_profiles.describe(primary)["color"]
    if not isinstance(color, str) or (color and not re.fullmatch(r"#[a-fA-F0-9]{6}", color)):
        return jsonify(ok=False, error="Vælg en gyldig filamentfarve."), 400
    validation_error = ""
    if not fast_slice:
        try:
            validation_error = _validate_selected_slice_profiles(
                _resolve_bambustudio_executable(),
                printer_profile,
                print_profile,
                filament_profile,
                process_overrides,
                private=primary,
            )
        except Exception as exc:
            validation_error = f"Kunne ikke validere slicer-profiler: {exc}"

    if validation_error:
        return jsonify({"ok": False, "error": validation_error}), 400

    try:
        match = body.get("filament_match")
        assignment = None
        info = {} if match is not None else None
        plate = _prepare_plate(body, row, printer_profile, print_profile, filament_profile, process_overrides, private, info)
        if not plate and printer_profile and filament_profile:
            machine_path, _, material_path = _resolve_selected_profile_jsons(
                _resolve_bambustudio_executable(), printer_profile, print_profile,
                "" if primary else filament_profile, auto_pick_when_blank=False)
            selected_flow = nozzle_right_flow if print_nozzle == "right" else nozzle_left_flow
            slice_materials.require_variant(primary or _read_profile_json_payload(Path(material_path)) or {}, selected_flow)
            if slice_materials.has_special_flow(nozzle_left_flow, nozzle_right_flow):
                slice_materials.single_flow_args(_read_profile_json_payload(Path(machine_path)),
                                                 [nozzle_left_flow, nozzle_right_flow], 2 if print_nozzle == "right" else 1)
        if not plate and printer_profile and nozzle_left_diameter:
            size = re.search(r" (\d+\.\d+) nozzle$", printer_profile)
            if size and (nozzle_left_diameter != size[1] or
                         (nozzle_right_diameter and nozzle_right_diameter != size[1])):
                raise ValueError("Dysevalg matcher ikke printerprofilen. Brug filamenterne til blandede diametre.")
        source_model = body.get("source_model")
        if source_model is not None and (ext != ".3mf" or type(source_model) is not int or not 1 <= source_model <= 32):
            raise ValueError("Ugyldigt modelnummer.")
        source_plate = body.get("source_plate", 1)
        if type(source_plate) is not int or source_plate < 1:
            raise ValueError("Ugyldig plade.")
        geometry = slice_geometry.transform(body.get("geometry", {}))
        if geometry.get("edits") and ext != ".3mf":
            raise ValueError("Vælg en 3MF-fil for at ændre enkelte dele.")
        if plate and "paint" in plate and (not isinstance(body.get("parts", []), list)
                                           or len(plate["part_paint"]) != len(body.get("parts", []))):
            raise ValueError("Der mangler maling for en af pladens modeller.")
        if "parts" in body:
            if plate and "paint" not in plate and not plate.get("roles"):
                raise ValueError("Brug fordeling på samme model for at slice pladens dele sammen.")
            geometry["parts"] = _prepare_model_parts(body["parts"])
        if plate and plate.get("layout") and (geometry["x"] or geometry["y"]):
            raise ValueError("Brug X og Y i objektlisten. Nulstil modellens position først.")
        if (geometry["x"] or geometry["y"]) and plate and plate.get("extra"):
            raise ValueError("Flere separate objekter placeres automatisk. Nulstil X og Y.")
        if geometry == slice_geometry.transform({}) and not (plate and "paint" in plate):
            geometry = None
        if match is not None:
            model, _, size = printer_profile.removesuffix(" nozzle").rpartition(" ")
            if not plate:
                _slice_machine_catalog(_read_bambustudio_profiles(), info)
            for name, profile in private.items():
                info[name] = filament_profiles.describe(profile)
            selected = plate["rows"] if plate else [dict(profile=filament_profile, color=color, diameter=size,
                flow=(nozzle_right_flow if print_nozzle == "right" else nozzle_left_flow) or "standard", slot=1)]
            materials = []
            for item in selected:
                pos = item.get("extruder")
                side = {1: "left", 2: "right"}.get(pos, print_nozzle)
                materials.append(dict(item, material=info.get(item["profile"], {}).get("material", ""), side=side))
            with closing(get_conn()) as db:
                assignment = printer_api.check_assignment(db, int(current_user.id), match, materials, model)
    except printer_filaments.Changed as exc:
        return jsonify(ok=False, error=str(exc), resync=True), 409
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    if plate:
        # CLI routing owns physical nozzle diameters and filament assignments.
        nozzle_left_diameter = nozzle_right_diameter = ""
        for key in slice_materials.ROLES:
            process_overrides.pop(key, None)

    if not fast_slice:
        try:
            _save_user_slice_selection(
                int(current_user.id),
                {
                    "printer_profile": printer_profile,
                    "print_profile": print_profile,
                    "filament_profile": filament_profile,
                    "support_mode": support_mode,
                    "support_type": support_type,
                    "support_style": support_style,
                    "nozzle_left_diameter": nozzle_left_diameter,
                    "nozzle_right_diameter": nozzle_right_diameter,
                    "nozzle_left_flow": nozzle_left_flow,
                    "nozzle_right_flow": nozzle_right_flow,
                    "print_nozzle": print_nozzle,
                    "rotation_x_degrees": rotation_x_degrees,
                    "rotation_y_degrees": rotation_y_degrees,
                    "rotation_z_degrees": rotation_z_degrees,
                    "lift_z_mm": lift_z_mm,
                    "bed_width_mm": bed_width_mm,
                    "bed_depth_mm": bed_depth_mm,
                    "process_overrides": process_overrides,
                },
            )
        except Exception:
            # Preference persistence should never block the actual slice request.
            pass

    profile_details = []
    if fast_slice:
        profile_details.append("fast_slice=on")
        profile_details.append("ui_settings=none")
        if BAMBUSTUDIO_FAST_PRINTER_PROFILE:
            profile_details.append(f"fast_printer={BAMBUSTUDIO_FAST_PRINTER_PROFILE}")
        if BAMBUSTUDIO_FAST_PRINT_PROFILE:
            profile_details.append(f"fast_print={BAMBUSTUDIO_FAST_PRINT_PROFILE}")
        if BAMBUSTUDIO_FAST_FILAMENT_PROFILE:
            profile_details.append(f"fast_filament={BAMBUSTUDIO_FAST_FILAMENT_PROFILE}")
    if printer_profile:
        profile_details.append(f"printer={printer_profile}")
    if print_profile:
        profile_details.append(f"print={print_profile}")
    if filament_profile:
        profile_details.append("filament=privat" if primary else f"filament={filament_profile}")
    if abs(rotation_x_degrees) >= 1e-6 or abs(rotation_y_degrees) >= 1e-6 or abs(rotation_z_degrees) >= 1e-6:
        profile_details.append(
            f"rotation=({rotation_x_degrees},{rotation_y_degrees},{rotation_z_degrees})deg"
        )
    profile_details.append("snap_to_plate=on")
    if support_mode != "auto" or support_type or support_style:
        support_txt = [f"support={support_mode}"]
        if support_type:
            support_txt.append(f"type={support_type}")
        if support_style:
            support_txt.append(f"style={support_style}")
        profile_details.append("/".join(support_txt))
    if nozzle_left_diameter or nozzle_right_diameter or nozzle_left_flow or nozzle_right_flow:
        nozzle_txt = [
            f"L={nozzle_left_diameter or 'auto'}/{nozzle_left_flow or 'auto'}",
            f"R={nozzle_right_diameter or 'auto'}/{nozzle_right_flow or 'auto'}",
        ]
        profile_details.append(f"nozzle({' '.join(nozzle_txt)})")
    if print_nozzle:
        profile_details.append(f"print_nozzle={print_nozzle}")
    if bed_width_mm > 0.0 and bed_depth_mm > 0.0:
        profile_details.append(f"bed={bed_width_mm}x{bed_depth_mm}mm")
    if process_overrides:
        profile_details.append(f"process_overrides={len(process_overrides)}")
    profile_txt = ", ".join(profile_details) if profile_details else "default profiler"
    log_activity(
        kind="slice",
        action="requested",
        message=f"Slice bestilt ({profile_txt})",
        level="info",
        folder_path=str(row["folder_path"] or ""),
        target=str(row["filename"] or ""),
        actor=str(current_user.username or ""),
        file_id=int(file_id),
    )

    queued = enqueue_slice_job(
        int(file_id),
        str(current_user.username or ""),
        printer_profile=printer_profile,
        print_profile=print_profile,
        filament_profile=filament_profile,
        support_mode=support_mode,
        support_type=support_type,
        support_style=support_style,
        nozzle_left_diameter=nozzle_left_diameter,
        nozzle_right_diameter=nozzle_right_diameter,
        nozzle_left_flow=nozzle_left_flow,
        nozzle_right_flow=nozzle_right_flow,
        rotation_x_degrees=rotation_x_degrees,
        rotation_y_degrees=rotation_y_degrees,
        rotation_z_degrees=rotation_z_degrees,
        lift_z_mm=lift_z_mm,
        bed_width_mm=bed_width_mm,
        bed_depth_mm=bed_depth_mm,
        process_overrides=process_overrides,
        fast_slice=fast_slice,
        plate=plate,
        geometry=geometry,
        source_plate=source_plate,
        source_model=source_model,
        private_filaments=private,
        filament_color=color.upper(),
        assignment=assignment,
    )
    return jsonify(
        {
            "ok": True,
            "queued": True,
            "already_running": not queued,
            "job_id": queued,
            "profiles": {
                "printer_profile": printer_profile,
                "print_profile": print_profile,
                "filament_profile": filament_profile,
                "support_mode": support_mode,
                "support_type": support_type,
                "support_style": support_style,
                "nozzle_left_diameter": nozzle_left_diameter,
                "nozzle_right_diameter": nozzle_right_diameter,
                "nozzle_left_flow": nozzle_left_flow,
                "nozzle_right_flow": nozzle_right_flow,
                "print_nozzle": print_nozzle,
                "rotation_x_degrees": rotation_x_degrees,
                "rotation_y_degrees": rotation_y_degrees,
                "rotation_z_degrees": rotation_z_degrees,
                "lift_z_mm": lift_z_mm,
                "bed_width_mm": bed_width_mm,
                "bed_depth_mm": bed_depth_mm,
                "process_overrides": process_overrides,
                "fast_slice": fast_slice,
            },
        }
    )


@app.route("/api/files/printed-batch", methods=["POST"])
@login_required
def api_files_printed_batch():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin kan markere filer som printet"}), 403

    body = request.get_json(silent=True) or {}
    raw_ids = body.get("file_ids")
    printed = bool(parse_bool(body.get("printed", True)))

    if not isinstance(raw_ids, list):
        return jsonify({"ok": False, "error": "file_ids skal være en liste"}), 400

    file_ids: list[int] = []
    seen: set[int] = set()
    for raw in raw_ids:
        try:
            fid = int(raw)
        except Exception:
            continue
        if fid <= 0 or fid in seen:
            continue
        seen.add(fid)
        file_ids.append(fid)

    if not file_ids:
        return jsonify({"ok": False, "error": "Ingen gyldige filer valgt"}), 400

    placeholders = ",".join("?" for _ in file_ids)
    now = now_iso() if printed else None
    by_user = str(current_user.username or "") if printed else None
    updated_ids: list[int] = []

    with closing(get_conn()) as conn:
        rows = conn.execute(
            f"SELECT * FROM files WHERE id IN ({placeholders})",
            tuple(file_ids),
        ).fetchall()

        for row in rows:
            if not user_can_access_file(current_user, row, "manage"):
                return jsonify({"ok": False, "error": "Ingen rettighed til en eller flere filer"}), 403
            updated_ids.append(int(row["id"]))

        if not updated_ids:
            return jsonify({"ok": False, "error": "Ingen filer fundet"}), 404

        update_placeholders = ",".join("?" for _ in updated_ids)
        conn.execute(
            f"""
            UPDATE files
            SET printed=?, printed_at=?, printed_by=?
            WHERE id IN ({update_placeholders})
            """,
            (
                1 if printed else 0,
                now,
                by_user,
                *tuple(updated_ids),
            ),
        )
        conn.commit()

    return jsonify({"ok": True, "updated": len(updated_ids), "ids": sorted(updated_ids), "printed": printed})


@app.route("/api/print-ready", methods=["POST"])
@login_required
def api_print_ready_create():
    body = request.get_json(silent=True) or {}
    try:
        rows, folder_paths, file_ids = _selected_print_ready_rows(
            current_user,
            body.get("file_ids"),
            body.get("folder_paths"),
            body.get("excluded_file_ids"),
            body.get("excluded_folder_paths"),
        )
        owner_user = _print_ready_owner_for_selection(current_user, rows)
        project_id = create_print_ready_project(
            owner_user,
            rows,
            folder_paths,
            file_ids,
            actor_username=str(current_user.username or ""),
        )
        project, err = get_print_ready_project_payload(project_id)
        if err is not None:
            return jsonify({"ok": False, "error": str(err.get("error") or "Projektet kunne ikke læses")}), int(err.get("status") or 500)
        return jsonify({"ok": True, "project": project})
    except PermissionError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 403
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Kunne ikke markere klar til print: {exc}"}), 500


@app.route("/api/print-ready/<int:project_id>", methods=["GET"])
@login_required
def api_print_ready_project(project_id: int):
    project, err = get_print_ready_project_payload(int(project_id))
    if err is not None:
        return jsonify({"ok": False, "error": str(err.get("error") or "Fejl")}), int(err.get("status") or 500)
    return jsonify({"ok": True, "project": project})


@app.route("/api/print-ready/<int:project_id>/metadata-batch", methods=["POST"])
@login_required
def api_print_ready_metadata_batch(project_id: int):
    body = request.get_json(silent=True) or {}
    raw_items = body.get("items")
    if not isinstance(raw_items, list):
        return jsonify({"ok": False, "error": "items skal være en liste"}), 400

    updated_ids: list[int] = []
    with closing(get_conn()) as conn:
        project = conn.execute(
            "SELECT * FROM print_ready_projects WHERE id=?",
            (int(project_id),),
        ).fetchone()
        if project is None:
            return jsonify({"ok": False, "error": "Projektet findes ikke"}), 404
        if not _can_access_print_ready_project(project):
            return jsonify({"ok": False, "error": "Ingen adgang"}), 403
        if str(project["status"] or "").strip().lower() != "draft":
            return jsonify({"ok": False, "error": "Projektet er allerede sendt"}), 400

        for item in raw_items:
            if not isinstance(item, dict):
                continue
            try:
                project_file_id = int(item.get("project_file_id") or item.get("id") or 0)
            except Exception:
                continue
            if project_file_id <= 0:
                continue

            row = conn.execute(
                "SELECT id FROM print_ready_project_files WHERE id=? AND project_id=?",
                (project_file_id, int(project_id)),
            ).fetchone()
            if row is None:
                continue

            note = str(item.get("note") or "").strip()
            try:
                quantity = int(item.get("quantity") or 1)
            except Exception:
                quantity = 1
            quantity = max(1, min(quantity, 1_000_000))
            try:
                scale_up_enabled, scale_up_value, scale_up_unit = normalize_scale_up_payload(item)
            except ValueError as exc:
                return jsonify({"ok": False, "error": str(exc)}), 400

            conn.execute(
                """
                UPDATE print_ready_project_files
                SET note=?, quantity=?, scale_up_enabled=?, scale_up_value=?, scale_up_unit=?
                WHERE id=? AND project_id=?
                """,
                (
                    note,
                    quantity,
                    scale_up_enabled,
                    scale_up_value,
                    scale_up_unit,
                    project_file_id,
                    int(project_id),
                ),
            )
            updated_ids.append(project_file_id)

        conn.commit()

    project_payload, err = get_print_ready_project_payload(int(project_id))
    if err is not None:
        return jsonify({"ok": False, "error": str(err.get("error") or "Projektet kunne ikke læses")}), int(err.get("status") or 500)
    return jsonify({"ok": True, "updated": len(updated_ids), "ids": updated_ids, "project": project_payload})


@app.route("/api/print-ready/<int:project_id>/production-info.pdf", methods=["GET"])
@login_required
def api_print_ready_pdf(project_id: int):
    try:
        project, files, attachment_map = _load_print_ready_for_download(int(project_id))
        pdf_bytes = build_print_ready_pdf(project, files, attachment_map)
    except FileNotFoundError:
        return jsonify({"ok": False, "error": "Projektet findes ikke"}), 404
    except PermissionError:
        return jsonify({"ok": False, "error": "Ingen adgang"}), 403
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Kunne ikke lave PDF: {exc}"}), 500

    name = sanitize_filename(f"produktions-info-{int(project_id)}.pdf")
    return send_file(
        io.BytesIO(pdf_bytes),
        mimetype="application/pdf",
        as_attachment=True,
        download_name=name,
    )


@app.route("/api/print-ready/<int:project_id>/files/<int:project_file_id>/download", methods=["GET"])
@login_required
def api_print_ready_project_file_download(project_id: int, project_file_id: int):
    project = _fetch_print_ready_project(int(project_id))
    if project is None:
        return jsonify({"ok": False, "error": "Projektet findes ikke"}), 404
    if not _can_access_print_ready_project(project):
        return jsonify({"ok": False, "error": "Ingen adgang"}), 403

    with closing(get_conn()) as conn:
        project_file_row = conn.execute(
            """
            SELECT id, project_id, file_id, filename, quantity
            FROM print_ready_project_files
            WHERE id=? AND project_id=?
            """,
            (int(project_file_id), int(project_id)),
        ).fetchone()

    if project_file_row is None:
        return jsonify({"ok": False, "error": "Projektfilen findes ikke"}), 404

    file_id = int(project_file_row["file_id"] or 0)
    with closing(get_conn()) as conn:
        file_row = conn.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()

    if file_row is None:
        return jsonify({"ok": False, "error": "Filen findes ikke"}), 404
    if not user_can_access_file(current_user, file_row, "view"):
        return jsonify({"ok": False, "error": "Ingen adgang"}), 403

    external_url = _external_link_url_from_row(file_row)
    if external_url:
        return redirect(external_url)

    try:
        path = file_disk_path(file_row)
    except Exception:
        return jsonify({"ok": False, "error": "Ugyldig filsti"}), 400

    if not path.exists() or not path.is_file():
        return jsonify({"ok": False, "error": "Filen findes ikke på disk"}), 404

    return send_file(
        path,
        as_attachment=True,
        download_name=_print_ready_download_filename(project_file_row),
    )


@app.route("/api/print-ready/<int:project_id>/projekt.zip", methods=["GET"])
@login_required
def api_print_ready_zip(project_id: int):
    try:
        project, files, attachment_map = _load_print_ready_for_download(int(project_id))
        zip_bytes = build_print_ready_zip(project, files, attachment_map)
    except FileNotFoundError:
        return jsonify({"ok": False, "error": "Projektet findes ikke"}), 404
    except PermissionError:
        return jsonify({"ok": False, "error": "Ingen adgang"}), 403
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Kunne ikke lave ZIP: {exc}"}), 500

    name_source = str(project["title"] or f"print-ready-{int(project_id)}")
    name = sanitize_filename(f"{name_source}.zip")
    return send_file(
        io.BytesIO(zip_bytes),
        mimetype="application/zip",
        as_attachment=True,
        download_name=name,
    )


@app.route("/api/print-ready", methods=["GET"])
@login_required
def api_print_ready_list():
    with closing(get_conn()) as conn:
        project_rows = conn.execute(
            """
            SELECT *
            FROM print_ready_projects
            WHERE owner_user_id=?
              AND lower(COALESCE(status, 'ready')) IN ('ready', 'cancelled')
            ORDER BY
                CASE lower(COALESCE(status, 'ready'))
                    WHEN 'ready' THEN 0
                    WHEN 'cancelled' THEN 1
                    ELSE 2
                END,
                id DESC
            LIMIT 200
            """,
            (int(current_user.id),),
        ).fetchall()
        items: list[dict] = []
        for project_row in project_rows:
            files = _print_ready_file_rows(conn, int(project_row["id"]))
            if not files:
                continue
            attachment_map = _attachment_rows_for_files(conn, [int(r["file_id"]) for r in files])
            project_asset_rows = _print_ready_project_asset_rows(conn, int(project_row["id"])) if current_user.is_admin else []
            items.append(serialize_print_ready_project(project_row, files, attachment_map, project_asset_rows))

    return jsonify({"ok": True, "items": items})


@app.route("/api/admin/print-ready", methods=["GET"])
@login_required
def api_admin_print_ready():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    with closing(get_conn()) as conn:
        project_rows = conn.execute(
            """
            SELECT *
            FROM print_ready_projects
            WHERE lower(COALESCE(status, 'ready')) IN ('ready', 'cancelled')
            ORDER BY
                CASE lower(COALESCE(status, 'ready'))
                    WHEN 'ready' THEN 0
                    WHEN 'cancelled' THEN 1
                    ELSE 2
                END,
                id DESC
            LIMIT 200
            """
        ).fetchall()
        items: list[dict] = []
        for project_row in project_rows:
            files = _print_ready_file_rows(conn, int(project_row["id"]))
            if not files:
                continue
            attachment_map = _attachment_rows_for_files(conn, [int(r["file_id"]) for r in files])
            project_asset_rows = _print_ready_project_asset_rows(conn, int(project_row["id"]))
            items.append(serialize_print_ready_project(project_row, files, attachment_map, project_asset_rows))

    return jsonify({"ok": True, "items": items})


@app.route("/api/finished-projects", methods=["GET"])
@login_required
def api_finished_projects_list():
    with closing(get_conn()) as conn:
        project_rows = conn.execute(
            """
            SELECT *
            FROM print_ready_projects
            WHERE owner_user_id=?
              AND lower(COALESCE(status, 'ready')) = 'completed'
            ORDER BY id DESC
            LIMIT 200
            """,
            (int(current_user.id),),
        ).fetchall()
        items: list[dict] = []
        for project_row in project_rows:
            files = _print_ready_file_rows(conn, int(project_row["id"]))
            if not files:
                continue
            attachment_map = _attachment_rows_for_files(conn, [int(r["file_id"]) for r in files])
            items.append(serialize_print_ready_project(project_row, files, attachment_map, []))

    return jsonify({"ok": True, "items": items})


@app.route("/api/admin/finished-projects", methods=["GET"])
@login_required
def api_admin_finished_projects():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    with closing(get_conn()) as conn:
        project_rows = conn.execute(
            """
            SELECT *
            FROM print_ready_projects
            WHERE lower(COALESCE(status, 'ready')) = 'completed'
            ORDER BY id DESC
            LIMIT 200
            """
        ).fetchall()
        items: list[dict] = []
        for project_row in project_rows:
            files = _print_ready_file_rows(conn, int(project_row["id"]))
            if not files:
                continue
            attachment_map = _attachment_rows_for_files(conn, [int(r["file_id"]) for r in files])
            project_asset_rows = _print_ready_project_asset_rows(conn, int(project_row["id"]))
            items.append(serialize_print_ready_project(project_row, files, attachment_map, project_asset_rows))

    return jsonify({"ok": True, "items": items})


@app.route("/api/admin/print-ready/<int:project_id>/cancel", methods=["POST"])
@login_required
def api_admin_print_ready_cancel(project_id: int):
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    project = _fetch_print_ready_project(int(project_id))
    if project is None:
        return jsonify({"ok": False, "error": "Projektet findes ikke"}), 404

    with closing(get_conn()) as conn:
        file_ids = [
            int(r["file_id"])
            for r in conn.execute(
                "SELECT file_id FROM print_ready_project_files WHERE project_id=? ORDER BY sort_order, id",
                (int(project_id),),
            ).fetchall()
        ]
        _set_files_printed_state(conn, file_ids, False, str(current_user.username or ""))
        conn.execute(
            "UPDATE print_ready_project_files SET printed_quantity=0 WHERE project_id=?",
            (int(project_id),),
        )
        conn.execute(
            "UPDATE print_ready_projects SET status=? WHERE id=?",
            ("cancelled", int(project_id)),
        )
        conn.commit()

    log_activity(
        kind="print-ready",
        action="cancel",
        message=f"Projekt annulleret: {int(project_id)} ({len(file_ids)} filer nulstillet fra printet)",
        level="info",
        folder_path=str(project["owner_home_folder"] or ""),
        target=str(project["title"] or f"Projekt #{int(project_id)}"),
        actor=str(current_user.username or ""),
    )

    return jsonify({"ok": True, "reset_printed_count": len(file_ids)})


@app.route("/api/admin/print-ready/<int:project_id>/merge", methods=["POST"])
@login_required
def api_admin_print_ready_merge(project_id: int):
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    body = request.get_json(silent=True) or {}
    try:
        target_project_id = int(body.get("target_project_id") or 0)
    except Exception:
        target_project_id = 0
    source_project_id = int(project_id)
    if target_project_id <= 0 or target_project_id == source_project_id:
        return jsonify({"ok": False, "error": "Vælg et andet projekt at flette ind i"}), 400

    mergeable_statuses = {"draft", "ready"}
    with closing(get_conn()) as conn:
        source = conn.execute(
            "SELECT * FROM print_ready_projects WHERE id=?",
            (source_project_id,),
        ).fetchone()
        target = conn.execute(
            "SELECT * FROM print_ready_projects WHERE id=?",
            (target_project_id,),
        ).fetchone()
        if source is None or target is None:
            return jsonify({"ok": False, "error": "Et af projekterne findes ikke længere"}), 404
        if int(source["owner_user_id"] or 0) != int(target["owner_user_id"] or 0):
            return jsonify({"ok": False, "error": "Kun projekter fra samme bruger kan flettes"}), 400

        source_status = str(source["status"] or "ready").strip().lower()
        target_status = str(target["status"] or "ready").strip().lower()
        if source_status not in mergeable_statuses or target_status not in mergeable_statuses:
            return jsonify({"ok": False, "error": "Færdige eller annullerede projekter kan ikke flettes"}), 400

        target_title = str(target["title"] or f"Projekt #{target_project_id}").strip()
        source_title = str(source["title"] or f"Projekt #{source_project_id}").strip()
        title_parts = [part.strip() for part in target_title.split(" & ") if part.strip()]
        existing_title_parts = {part.casefold() for part in title_parts}
        for part in (part.strip() for part in source_title.split(" & ")):
            if part and part.casefold() not in existing_title_parts:
                title_parts.append(part)
                existing_title_parts.add(part.casefold())
        merged_title = " & ".join(title_parts) or target_title or source_title

        source_files = conn.execute(
            "SELECT id FROM print_ready_project_files WHERE project_id=? ORDER BY sort_order, id",
            (source_project_id,),
        ).fetchall()
        max_sort_row = conn.execute(
            "SELECT COALESCE(MAX(sort_order), 0) AS value FROM print_ready_project_files WHERE project_id=?",
            (target_project_id,),
        ).fetchone()
        next_sort = int((max_sort_row["value"] if max_sort_row is not None else 0) or 0)
        for source_file in source_files:
            next_sort += 1
            conn.execute(
                "UPDATE print_ready_project_files SET project_id=?, sort_order=? WHERE id=?",
                (target_project_id, next_sort, int(source_file["id"])),
            )

        conn.execute(
            "UPDATE print_ready_project_assets SET project_id=? WHERE project_id=?",
            (target_project_id, source_project_id),
        )
        conn.execute(
            "UPDATE share_links SET project_id=? WHERE project_id=?",
            (target_project_id, source_project_id),
        )
        conn.execute(
            "UPDATE print_ready_projects SET status='ready', title=? WHERE id=?",
            (merged_title, target_project_id),
        )
        conn.execute("DELETE FROM print_ready_projects WHERE id=?", (source_project_id,))
        conn.commit()

    log_activity(
        kind="print-ready",
        action="merge",
        message=f"Projekter flettet: {source_project_id} -> {target_project_id} ({len(source_files)} filer flyttet)",
        level="info",
        folder_path=str(target["owner_home_folder"] or ""),
        target=merged_title,
        actor=str(current_user.username or ""),
    )

    payload, err = get_print_ready_project_payload(target_project_id)
    if err is not None:
        return jsonify({"ok": True, "target_project_id": target_project_id, "moved_file_count": len(source_files)})
    return jsonify({
        "ok": True,
        "target_project_id": target_project_id,
        "moved_file_count": len(source_files),
        "project": payload,
    })


@app.route("/api/admin/print-ready/<int:project_id>/delete", methods=["POST"])
@login_required
def api_admin_print_ready_delete(project_id: int):
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    project = _fetch_print_ready_project(int(project_id))
    if project is None:
        return jsonify({"ok": False, "error": "Projektet findes ikke"}), 404

    status_value = str(project["status"] or "ready").strip().lower()
    if status_value != "cancelled":
        return jsonify({"ok": False, "error": "Kun annullerede projekter kan slettes"}), 400

    with closing(get_conn()) as conn:
        count_row = conn.execute(
            "SELECT COUNT(*) AS c FROM print_ready_project_files WHERE project_id=?",
            (int(project_id),),
        ).fetchone()
        asset_rows = conn.execute(
            "SELECT file_id, rel_name FROM print_ready_project_assets WHERE project_id=?",
            (int(project_id),),
        ).fetchall()
        file_count = int((count_row["c"] if count_row is not None else 0) or 0)
        conn.execute("DELETE FROM print_ready_projects WHERE id=?", (int(project_id),))
        conn.commit()

    removed_asset_file_ids: set[int] = set()
    for asset_row in asset_rows:
        asset_file_id = int(_row_value(asset_row, "file_id", 0) or 0)
        if asset_file_id > 0:
            if asset_file_id not in removed_asset_file_ids:
                removed_asset_file_ids.add(asset_file_id)
                _delete_file_row_and_disk(asset_file_id)
        else:
            _safe_remove_print_ready_project_upload(str(asset_row["rel_name"] or ""))

    log_activity(
        kind="print-ready",
        action="delete",
        message=f"Annulleret projekt slettet: {int(project_id)} ({file_count} filer)",
        level="info",
        folder_path=str(project["owner_home_folder"] or ""),
        target=str(project["title"] or f"Projekt #{int(project_id)}"),
        actor=str(current_user.username or ""),
    )

    return jsonify({"ok": True, "deleted_project_id": int(project_id)})


@app.route("/api/admin/print-ready/<int:project_id>/project-files", methods=["POST"])
@login_required
def api_admin_print_ready_project_assets_upload(project_id: int):
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    project = _fetch_print_ready_project(int(project_id))
    if project is None:
        return jsonify({"ok": False, "error": "Projektet findes ikke"}), 404

    uploads = request.files.getlist("project_files")
    if not uploads:
        uploads = request.files.getlist("files")
    if not uploads:
        uploads = [
            upload
            for upload in request.files.values()
            if upload is not None and str(getattr(upload, "filename", "") or "").strip()
        ]

    valid_uploads = [u for u in uploads if u and str(getattr(u, "filename", "") or "").strip()]
    if not valid_uploads:
        return jsonify({"ok": False, "error": "Ingen projektfiler modtaget"}), 400

    created_items: list[dict] = []
    skipped: list[str] = []
    try:
        project_folder = ensure_print_ready_project_files_folder(project)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Kunne ikke oprette projektmappe: {exc}"}), 500

    for upload in valid_uploads:
        original_name = sanitize_filename(str(upload.filename or "projektfil"))
        if not _is_allowed_print_ready_project_file(original_name):
            reason = _unsupported_print_ready_project_file_error(original_name)
            skipped.append(reason)
            log_rejected_file_type(
                original_name,
                reason,
                context="project-file-upload",
                actor=str(current_user.username or ""),
                folder_path=str(project["owner_home_folder"] or ""),
                source="server",
            )
            continue

        size_guess = _attachment_size_from_filestorage(upload)
        if size_guess > PRINT_READY_PROJECT_FILE_MAX_BYTES:
            skipped.append(f"{original_name}: for stor fil")
            continue

        ext = str(Path(original_name).suffix or "").lower()
        tmp_path = DATA_DIR / f"print-ready-project-upload-{secrets.token_hex(16)}{ext}"
        try:
            try:
                upload.stream.seek(0)
            except Exception:
                pass
            upload.save(tmp_path)
            file_size = int(tmp_path.stat().st_size)
        except Exception as exc:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass
            skipped.append(f"{original_name}: kunne ikke gemmes ({exc})")
            continue

        if file_size > PRINT_READY_PROJECT_FILE_MAX_BYTES:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass
            skipped.append(f"{original_name}: for stor fil")
            continue

        uploaded_by = str(current_user.username or "")
        created_file_id = 0
        try:
            file_row = commit_uploaded_file(
                tmp_path,
                project_folder,
                original_name,
                uploaded_by,
                None,
            )
            created_file_id = int(file_row["id"] or 0)
            stored_name = str(file_row["filename"] or original_name)
            rel_name = str(file_row["rel_path"] or upload_relative_path(project_folder, stored_name))
            mime_type = str(file_row["mime_type"] or guess_mime(stored_name, ext))
            file_size = int(file_row["file_size"] or file_size)
            uploaded_at = now_iso()
            with closing(get_conn()) as conn:
                cur = conn.execute(
                    """
                    INSERT INTO print_ready_project_assets(
                        project_id, file_id, rel_name, original_name, mime_type, file_size, uploaded_by, uploaded_at
                    ) VALUES(?,?,?,?,?,?,?,?)
                    """,
                    (
                        int(project_id),
                        created_file_id,
                        rel_name,
                        stored_name,
                        mime_type,
                        file_size,
                        uploaded_by,
                        uploaded_at,
                    ),
                )
                row = conn.execute(
                    """
                    SELECT id, project_id, file_id, rel_name, original_name, mime_type, file_size, uploaded_by, uploaded_at
                    FROM print_ready_project_assets
                    WHERE id=?
                    """,
                    (int(cur.lastrowid),),
                ).fetchone()
                conn.commit()
            if row is not None:
                created_items.append(serialize_print_ready_project_asset_row(row))
        except Exception as exc:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass
            if created_file_id > 0:
                _delete_file_row_and_disk(created_file_id)
            skipped.append(f"{original_name}: kunne ikke gemmes ({exc})")
            continue

    if not created_items:
        err = skipped[0] if skipped else "Ingen projektfiler blev uploadet"
        return jsonify({"ok": False, "error": err, "skipped": skipped}), 400

    log_activity(
        kind="print-ready",
        action="project-file-upload",
        message=f"{len(created_items)} projektfil(er) gemt i projekt {int(project_id)}",
        level="info",
        folder_path=str(project["owner_home_folder"] or ""),
        target=str(project["title"] or f"Projekt #{int(project_id)}"),
        actor=str(current_user.username or ""),
    )

    return jsonify(
        {
            "ok": True,
            "created": len(created_items),
            "items": created_items,
            "skipped": skipped,
        }
    )


@app.route("/api/admin/print-ready/<int:project_id>/project-files/<int:asset_id>/download", methods=["GET"])
@login_required
def api_admin_print_ready_project_asset_download(project_id: int, asset_id: int):
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    with closing(get_conn()) as conn:
        row = conn.execute(
            """
            SELECT id, project_id, file_id, rel_name, original_name, mime_type, file_size, uploaded_by, uploaded_at
            FROM print_ready_project_assets
            WHERE id=? AND project_id=?
            """,
            (int(asset_id), int(project_id)),
        ).fetchone()

    if row is None:
        return jsonify({"ok": False, "error": "Projektfilen findes ikke"}), 404

    file_id = int(_row_value(row, "file_id", 0) or 0)
    if file_id > 0:
        with closing(get_conn()) as conn:
            file_row = conn.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
        if file_row is None:
            return jsonify({"ok": False, "error": "Projektfilen findes ikke på disk"}), 404
        try:
            path = file_disk_path(file_row)
        except Exception:
            return jsonify({"ok": False, "error": "Ugyldig projektfilsti"}), 400
        download_name = str(file_row["filename"] or row["original_name"] or path.name)
        mime_type = str(file_row["mime_type"] or row["mime_type"] or "application/octet-stream")
    else:
        try:
            path = _print_ready_project_upload_abs_path_from_rel(str(row["rel_name"] or ""))
        except Exception:
            return jsonify({"ok": False, "error": "Ugyldig projektfilsti"}), 400
        download_name = str(row["original_name"] or path.name)
        mime_type = str(row["mime_type"] or "application/octet-stream")

    if not path.exists() or not path.is_file():
        return jsonify({"ok": False, "error": "Projektfilen findes ikke på disk"}), 404

    return send_file(
        path,
        mimetype=mime_type,
        as_attachment=True,
        download_name=download_name,
    )


@app.route("/api/admin/print-ready/<int:project_id>/project-files/<int:asset_id>", methods=["DELETE"])
@login_required
def api_admin_print_ready_project_asset_delete(project_id: int, asset_id: int):
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    project = _fetch_print_ready_project(int(project_id))
    if project is None:
        return jsonify({"ok": False, "error": "Projektet findes ikke"}), 404

    with closing(get_conn()) as conn:
        row = conn.execute(
            """
            SELECT id, project_id, file_id, rel_name, original_name
            FROM print_ready_project_assets
            WHERE id=? AND project_id=?
            """,
            (int(asset_id), int(project_id)),
        ).fetchone()
        if row is None:
            return jsonify({"ok": False, "error": "Projektfilen findes ikke"}), 404
        file_id = int(_row_value(row, "file_id", 0) or 0)
        remaining_file_refs = 0
        if file_id > 0:
            ref_row = conn.execute(
                "SELECT COUNT(*) AS c FROM print_ready_project_assets WHERE file_id=? AND id<>?",
                (file_id, int(asset_id)),
            ).fetchone()
            remaining_file_refs = int((ref_row["c"] if ref_row is not None else 0) or 0)
        conn.execute(
            "DELETE FROM print_ready_project_assets WHERE id=? AND project_id=?",
            (int(asset_id), int(project_id)),
        )
        conn.commit()

    if file_id > 0:
        if remaining_file_refs <= 0:
            _delete_file_row_and_disk(file_id)
    else:
        _safe_remove_print_ready_project_upload(str(row["rel_name"] or ""))
    log_activity(
        kind="print-ready",
        action="project-file-delete",
        message=f"Projektfil slettet fra projekt {int(project_id)}: {str(row['original_name'] or '')}",
        level="info",
        folder_path=str(project["owner_home_folder"] or ""),
        target=str(project["title"] or f"Projekt #{int(project_id)}"),
        actor=str(current_user.username or ""),
    )
    return jsonify({"ok": True, "deleted_project_file_id": int(asset_id)})


def _set_files_printed_state(conn: sqlite3.Connection, file_ids: list[int], printed: bool, actor: str) -> None:
    ids = _normalize_positive_ids(file_ids)
    if not ids:
        return
    placeholders = ",".join("?" for _ in ids)
    now_value = now_iso() if printed else None
    by_user = str(actor or "") if printed else None
    conn.execute(
        f"""
        UPDATE files
        SET printed=?, printed_at=?, printed_by=?
        WHERE id IN ({placeholders})
        """,
        (
            1 if printed else 0,
            now_value,
            by_user,
            *tuple(ids),
        ),
    )


@app.route("/api/admin/print-ready/<int:project_id>/file/<int:file_id>/complete", methods=["POST"])
@login_required
def api_admin_print_ready_complete_file(project_id: int, file_id: int):
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    project = _fetch_print_ready_project(int(project_id))
    if project is None:
        return jsonify({"ok": False, "error": "Projektet findes ikke"}), 404

    body = request.get_json(silent=True) or {}
    send_sms = bool(parse_bool(body.get("send_sms")))
    try:
        printed_increment = int(body.get("printed_increment") or 1)
    except Exception:
        printed_increment = 1

    with closing(get_conn()) as conn:
        row = conn.execute(
            """
            SELECT
                pf.id AS project_file_id,
                pf.file_id,
                pf.quantity,
                pf.printed_quantity,
                f.id AS file_row_id,
                f.printed AS file_printed
            FROM print_ready_project_files pf
            LEFT JOIN files f ON f.id = pf.file_id
            WHERE pf.project_id=? AND pf.file_id=?
            ORDER BY pf.sort_order, pf.id
            LIMIT 1
            """,
            (int(project_id), int(file_id)),
        ).fetchone()
        if row is None:
            return jsonify({"ok": False, "error": "Filen findes ikke i projektet"}), 404
        if row["file_row_id"] is None:
            return jsonify({"ok": False, "error": "Filen findes ikke længere"}), 404

        quantity = max(1, int(_row_value(row, "quantity", 1) or 1))
        try:
            current_printed_quantity = int(_row_value(row, "printed_quantity", 0) or 0)
        except Exception:
            current_printed_quantity = 0
        current_printed_quantity = max(0, min(quantity, current_printed_quantity))
        if current_printed_quantity <= 0 and bool(int(_row_value(row, "file_printed", 0) or 0)):
            current_printed_quantity = quantity
        increment = max(1, min(quantity, int(printed_increment or 1)))
        new_printed_quantity = min(quantity, current_printed_quantity + increment)

        file_ids_for_project = [
            int(r["file_id"])
            for r in conn.execute(
                "SELECT file_id FROM print_ready_project_files WHERE project_id=? ORDER BY sort_order, id",
                (int(project_id),),
            ).fetchall()
        ]

        conn.execute(
            """
            UPDATE print_ready_project_files
            SET printed_quantity=?
            WHERE project_id=? AND file_id=?
            """,
            (new_printed_quantity, int(project_id), int(file_id)),
        )
        _set_files_printed_state(
            conn,
            [int(file_id)],
            bool(new_printed_quantity >= quantity),
            str(current_user.username or ""),
        )
        files = _print_ready_file_rows(conn, int(project_id))
        attachment_map = _attachment_rows_for_files(conn, [int(r["file_id"]) for r in files])
        project_asset_rows = _print_ready_project_asset_rows(conn, int(project_id))
        conn.commit()

    payload = serialize_print_ready_project(project, files, attachment_map, project_asset_rows)

    log_activity(
        kind="print-ready",
        action="complete-file",
        message=(
            f"Fil opdateret printet i projekt {int(project_id)}: "
            f"file_id={int(file_id)} ({new_printed_quantity}/{quantity})"
        ),
        level="info",
        folder_path=str(project["owner_home_folder"] or ""),
        target=str(project["title"] or f"Projekt #{int(project_id)}"),
        actor=str(current_user.username or ""),
        file_id=int(file_id),
    )

    sms_sent = False
    sms_error = ""
    if send_sms:
        try:
            printed_ids = [int(item["file_id"]) for item in payload.get("files", []) if bool(item.get("printed"))]
            if not printed_ids:
                printed_ids = _normalize_positive_ids(file_ids_for_project)
            sms_sent, sms_error = _send_project_printed_sms(
                project_row=project,
                printed_file_ids=printed_ids,
                actor_username=str(current_user.username or ""),
                actor_user_id=int(current_user.id),
            )
        except Exception as exc:
            sms_sent = False
            sms_error = str(exc)[:240] or "Kunne ikke sende SMS"

    return jsonify(
        {
            "ok": True,
            "project": payload,
            "updated_file_id": int(file_id),
            "updated_printed_quantity": int(new_printed_quantity),
            "quantity": int(quantity),
            "printed": bool(new_printed_quantity >= quantity),
            "sms_sent": bool(sms_sent),
            "sms_error": str(sms_error or ""),
        }
    )


@app.route("/api/admin/print-ready/<int:project_id>/file/<int:file_id>/uncomplete", methods=["POST"])
@login_required
def api_admin_print_ready_uncomplete_file(project_id: int, file_id: int):
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    project = _fetch_print_ready_project(int(project_id))
    if project is None:
        return jsonify({"ok": False, "error": "Projektet findes ikke"}), 404

    with closing(get_conn()) as conn:
        row = conn.execute(
            """
            SELECT
                pf.id AS project_file_id,
                pf.file_id,
                pf.quantity,
                f.id AS file_row_id
            FROM print_ready_project_files pf
            LEFT JOIN files f ON f.id = pf.file_id
            WHERE pf.project_id=? AND pf.file_id=?
            ORDER BY pf.sort_order, pf.id
            LIMIT 1
            """,
            (int(project_id), int(file_id)),
        ).fetchone()
        if row is None:
            return jsonify({"ok": False, "error": "Filen findes ikke i projektet"}), 404
        if row["file_row_id"] is None:
            return jsonify({"ok": False, "error": "Filen findes ikke længere"}), 404

        quantity = max(1, int(_row_value(row, "quantity", 1) or 1))

        conn.execute(
            """
            UPDATE print_ready_project_files
            SET printed_quantity=0
            WHERE project_id=? AND file_id=?
            """,
            (int(project_id), int(file_id)),
        )
        _set_files_printed_state(conn, [int(file_id)], False, str(current_user.username or ""))
        files = _print_ready_file_rows(conn, int(project_id))
        attachment_map = _attachment_rows_for_files(conn, [int(r["file_id"]) for r in files])
        project_asset_rows = _print_ready_project_asset_rows(conn, int(project_id))
        conn.commit()

    payload = serialize_print_ready_project(project, files, attachment_map, project_asset_rows)

    log_activity(
        kind="print-ready",
        action="uncomplete-file",
        message=f"Printet-status nulstillet i projekt {int(project_id)}: file_id={int(file_id)}",
        level="info",
        folder_path=str(project["owner_home_folder"] or ""),
        target=str(project["title"] or f"Projekt #{int(project_id)}"),
        actor=str(current_user.username or ""),
        file_id=int(file_id),
    )

    return jsonify(
        {
            "ok": True,
            "project": payload,
            "updated_file_id": int(file_id),
            "updated_printed_quantity": 0,
            "quantity": int(quantity),
            "printed": False,
        }
    )


@app.route("/api/admin/print-ready/<int:project_id>/mark-all-printed", methods=["POST"])
@login_required
def api_admin_print_ready_mark_all_printed(project_id: int):
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    project = _fetch_print_ready_project(int(project_id))
    if project is None:
        return jsonify({"ok": False, "error": "Projektet findes ikke"}), 404

    with closing(get_conn()) as conn:
        file_ids = [
            int(r["file_id"])
            for r in conn.execute(
                "SELECT file_id FROM print_ready_project_files WHERE project_id=? ORDER BY sort_order, id",
                (int(project_id),),
            ).fetchall()
        ]
        if not file_ids:
            return jsonify({"ok": False, "error": "Projektet indeholder ingen filer"}), 400

        _set_files_printed_state(conn, file_ids, True, str(current_user.username or ""))
        conn.execute(
            """
            UPDATE print_ready_project_files
            SET printed_quantity=MAX(1, COALESCE(quantity, 1))
            WHERE project_id=?
            """,
            (int(project_id),),
        )

        files = _print_ready_file_rows(conn, int(project_id))
        attachment_map = _attachment_rows_for_files(conn, [int(r["file_id"]) for r in files])
        project_asset_rows = _print_ready_project_asset_rows(conn, int(project_id))
        conn.commit()

    payload = serialize_print_ready_project(project, files, attachment_map, project_asset_rows)

    log_activity(
        kind="print-ready",
        action="mark-all-printed",
        message=f"Alle filer markeret som printet i projekt {int(project_id)} ({len(file_ids)} filer)",
        level="info",
        folder_path=str(project["owner_home_folder"] or ""),
        target=str(project["title"] or f"Projekt #{int(project_id)}"),
        actor=str(current_user.username or ""),
    )

    return jsonify(
        {
            "ok": True,
            "project": payload,
            "updated_file_count": len(file_ids),
            "printed_all": True,
        }
    )


@app.route("/api/admin/print-ready/<int:project_id>/clear-printed", methods=["POST"])
@login_required
def api_admin_print_ready_clear_printed(project_id: int):
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    project = _fetch_print_ready_project(int(project_id))
    if project is None:
        return jsonify({"ok": False, "error": "Projektet findes ikke"}), 404

    with closing(get_conn()) as conn:
        file_ids = [
            int(r["file_id"])
            for r in conn.execute(
                "SELECT file_id FROM print_ready_project_files WHERE project_id=? ORDER BY sort_order, id",
                (int(project_id),),
            ).fetchall()
        ]
        if not file_ids:
            return jsonify({"ok": False, "error": "Projektet indeholder ingen filer"}), 400

        _set_files_printed_state(conn, file_ids, False, str(current_user.username or ""))
        conn.execute(
            "UPDATE print_ready_project_files SET printed_quantity=0 WHERE project_id=?",
            (int(project_id),),
        )

        files = _print_ready_file_rows(conn, int(project_id))
        attachment_map = _attachment_rows_for_files(conn, [int(r["file_id"]) for r in files])
        project_asset_rows = _print_ready_project_asset_rows(conn, int(project_id))
        conn.commit()

    payload = serialize_print_ready_project(project, files, attachment_map, project_asset_rows)

    log_activity(
        kind="print-ready",
        action="clear-printed",
        message=f"Print-status nulstillet for hele projektet {int(project_id)} ({len(file_ids)} filer)",
        level="info",
        folder_path=str(project["owner_home_folder"] or ""),
        target=str(project["title"] or f"Projekt #{int(project_id)}"),
        actor=str(current_user.username or ""),
    )

    return jsonify(
        {
            "ok": True,
            "project": payload,
            "updated_file_count": len(file_ids),
            "printed_all": False,
        }
    )


@app.route("/api/admin/print-ready/<int:project_id>/complete", methods=["POST"])
@login_required
def api_admin_print_ready_complete_project(project_id: int):
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    project = _fetch_print_ready_project(int(project_id))
    if project is None:
        return jsonify({"ok": False, "error": "Projektet findes ikke"}), 404

    body = request.get_json(silent=True) or {}
    send_sms = bool(parse_bool(body.get("send_sms")))
    preserve_printed_state = bool(parse_bool(body.get("preserve_printed_state")))

    with closing(get_conn()) as conn:
        project_file_rows = conn.execute(
            """
            SELECT
                pf.file_id,
                pf.quantity,
                pf.printed_quantity,
                f.printed AS file_printed
            FROM print_ready_project_files pf
            LEFT JOIN files f ON f.id = pf.file_id
            WHERE pf.project_id=?
            ORDER BY pf.sort_order, pf.id
            """,
            (int(project_id),),
        ).fetchall()
        file_ids = [int(r["file_id"]) for r in project_file_rows]
        if not file_ids:
            return jsonify({"ok": False, "error": "Projektet indeholder ingen filer"}), 400

        if preserve_printed_state:
            for row in project_file_rows:
                quantity = max(1, int(_row_value(row, "quantity", 1) or 1))
                try:
                    printed_quantity = int(_row_value(row, "printed_quantity", 0) or 0)
                except Exception:
                    printed_quantity = 0
                printed_quantity = max(0, min(quantity, printed_quantity))
                if printed_quantity <= 0 and bool(int(_row_value(row, "file_printed", 0) or 0)):
                    printed_quantity = quantity
                if printed_quantity < quantity:
                    return jsonify({"ok": False, "error": "Alle antal skal være markeret som printet før projektet kan færdigmeldes"}), 400
        else:
            _set_files_printed_state(conn, file_ids, True, str(current_user.username or ""))
            conn.execute(
                """
                UPDATE print_ready_project_files
                SET printed_quantity=MAX(1, COALESCE(quantity, 1))
                WHERE project_id=?
                """,
                (int(project_id),),
            )
        conn.execute(
            "UPDATE print_ready_projects SET status=? WHERE id=?",
            ("completed", int(project_id)),
        )
        conn.commit()

    sms_sent = False
    sms_error = ""
    if send_sms:
        try:
            sms_sent, sms_error = _send_project_printed_sms(
                project_row=project,
                printed_file_ids=file_ids,
                actor_username=str(current_user.username or ""),
                actor_user_id=int(current_user.id),
            )
        except Exception as exc:
            sms_sent = False
            sms_error = str(exc)[:240] or "Kunne ikke sende SMS"

    log_activity(
        kind="print-ready",
        action="complete",
        message=f"Projekt markeret færdigprintet: {int(project_id)}",
        level="info",
        folder_path=str(project["owner_home_folder"] or ""),
        target=str(project["title"] or f"Projekt #{int(project_id)}"),
        actor=str(current_user.username or ""),
    )

    return jsonify(
        {
            "ok": True,
            "project_id": int(project_id),
            "completed": True,
            "sms_sent": bool(sms_sent),
            "sms_error": str(sms_error or ""),
        }
    )


@app.route("/api/print-ready/<int:project_id>/send", methods=["POST"])
@login_required
def api_print_ready_send(project_id: int):
    project = _fetch_print_ready_project(int(project_id))
    if project is None:
        return jsonify({"ok": False, "error": "Projektet findes ikke"}), 404
    if not _can_access_print_ready_project(project):
        return jsonify({"ok": False, "error": "Ingen adgang"}), 403

    if str(project["status"] or "").lower() == "ready":
        # Already sent; return current payload
        payload, err = get_print_ready_project_payload(int(project_id))
        if err is not None:
            return jsonify({"ok": False, "error": str(err.get("error") or "Fejl")}), int(err.get("status") or 500)
        return jsonify({"ok": True, "project": payload})

    payload_in = request.get_json(silent=True) or {}
    raw_project_name = payload_in.get("project_name", payload_in.get("title", ""))
    try:
        project_name = normalize_print_ready_project_name(raw_project_name)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    try:
        project_files_folder = ensure_print_ready_project_files_folder(project, project_name)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Kunne ikke oprette projektmappe: {exc}"}), 500

    with closing(get_conn()) as conn:
        conn.execute(
            """
            UPDATE print_ready_projects
            SET status=?, title=?, project_files_folder_path=?
            WHERE id=?
            """,
            ("ready", project_name, project_files_folder, int(project_id)),
        )
        conn.commit()

    log_activity(
        kind="print-ready",
        action="send",
        message=f"Projekt sendt til admin: {int(project_id)}",
        level="info",
        folder_path=str(project["owner_home_folder"] or ""),
        target=project_name,
        actor=str(current_user.username or ""),
    )

    payload, err = get_print_ready_project_payload(int(project_id))
    if err is not None:
        return jsonify({"ok": False, "error": str(err.get("error") or "Fejl")}), int(err.get("status") or 500)
    return jsonify({"ok": True, "project": payload})


@app.route("/api/print-ready/<int:project_id>/resend", methods=["POST"])
@login_required
def api_print_ready_resend(project_id: int):
    project = _fetch_print_ready_project(int(project_id))
    if project is None:
        return jsonify({"ok": False, "error": "Projektet findes ikke"}), 404
    if not _can_access_print_ready_project(project):
        return jsonify({"ok": False, "error": "Ingen adgang"}), 403

    status_value = str(project["status"] or "ready").strip().lower()
    if status_value != "completed":
        return jsonify({"ok": False, "error": "Kun færdige projekter kan sendes til print igen"}), 400

    try:
        new_project_id = clone_print_ready_project_for_resend(project, str(current_user.username or ""))
        payload, err = get_print_ready_project_payload(new_project_id)
        if err is not None:
            return jsonify({"ok": False, "error": str(err.get("error") or "Projektet kunne ikke læses")}), int(err.get("status") or 500)
        return jsonify({"ok": True, "project": payload, "source_project_id": int(project_id)})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Kunne ikke sende projektet til print igen: {exc}"}), 500


@app.route("/api/files/by-upload-client/<client_id>", methods=["GET"])
@login_required
def api_file_by_upload_client(client_id: str):
    key = str(client_id or "").strip()
    if not key:
        return jsonify({"ok": False, "error": "client_id mangler"}), 400

    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT * FROM files WHERE upload_client_id=? ORDER BY id DESC LIMIT 1",
            (key,),
        ).fetchone()

    if row is None:
        return jsonify({"ok": False, "error": "Fil ikke fundet"}), 404

    if not user_can_access_file(current_user, row, "view"):
        return jsonify({"ok": False, "error": "Ingen adgang"}), 403

    return jsonify({"ok": True, "item": serialize_file_row(row)})


@app.route("/api/files/auto-sort-presupported", methods=["POST"])
@login_required
def api_files_auto_sort_presupported():
    body = request.get_json(silent=True) or {}
    raw_file_ids = body.get("file_ids")
    file_ids = _normalize_unique_positive_ids(raw_file_ids if isinstance(raw_file_ids, list) else [])
    if not file_ids:
        return jsonify({"ok": True, "moved_count": 0, "moved_ids": [], "items": [], "skipped_count": 0})

    rows_by_id: dict[int, sqlite3.Row] = {}
    with closing(get_conn()) as conn:
        chunk_size = 800
        for idx in range(0, len(file_ids), chunk_size):
            chunk = file_ids[idx : idx + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"SELECT * FROM files WHERE id IN ({placeholders})",
                tuple(chunk),
            ).fetchall()
            for row in rows:
                rows_by_id[int(row["id"] or 0)] = row

    moved_ids: list[int] = []
    moved_items: list[dict[str, Any]] = []
    target_folders: set[str] = set()
    skipped_count = 0

    for file_id in file_ids:
        row = rows_by_id.get(int(file_id))
        if row is None:
            skipped_count += 1
            continue

        try:
            filename = str(row["filename"] or "").strip()
            source_folder = normalize_folder_path(str(row["folder_path"] or ""))
            source_parts = [part for part in source_folder.split("/") if part]
            if not filename_suggests_presupported(filename):
                continue
            if not source_folder or (source_parts and source_parts[-1].lower() == PRESUPPORTED_SORT_FOLDER_NAME.lower()):
                continue
            if not user_can_access_file(current_user, row, "view"):
                skipped_count += 1
                continue
            if not current_user.is_admin and not _same_actor_identity(row["uploaded_by"], current_user.username):
                skipped_count += 1
                continue
            if not permission_allows(permission_for_user_folder(current_user, source_folder), "upload"):
                skipped_count += 1
                continue

            target_folder = normalize_folder_path(f"{source_folder}/{PRESUPPORTED_SORT_FOLDER_NAME}")
            if not folder_allows_upload_target(target_folder, allow_users_subfolders=current_user.is_admin):
                skipped_count += 1
                continue
            if not current_user.is_admin and not user_daily_folder_allows_writes(current_user, target_folder):
                skipped_count += 1
                continue
            if not permission_allows(permission_for_user_folder(current_user, target_folder), "upload"):
                skipped_count += 1
                continue

            ensure_upload_folder_hierarchy(target_folder, owner_user_id=int(current_user.id))
            _, target_abs = folder_abs_path(target_folder)

            with closing(get_conn()) as conn:
                fresh = conn.execute("SELECT * FROM files WHERE id=?", (int(file_id),)).fetchone()
                if fresh is None:
                    skipped_count += 1
                    continue

                fresh_folder = normalize_folder_path(str(fresh["folder_path"] or ""))
                if fresh_folder != source_folder or not filename_suggests_presupported(str(fresh["filename"] or "")):
                    skipped_count += 1
                    continue
                if not user_can_access_file(current_user, fresh, "view"):
                    skipped_count += 1
                    continue

                source_path = file_disk_path(fresh)
                if not source_path.exists() or not source_path.is_file():
                    skipped_count += 1
                    continue

                target_name = _allocate_unique_move_filename(conn, target_folder, str(fresh["filename"] or ""), int(file_id))
                target_path = (target_abs / target_name).resolve()
                if not _is_relative_to(UPLOAD_ROOT, target_path):
                    skipped_count += 1
                    continue

                moved_disk = False
                try:
                    shutil.move(str(source_path), str(target_path))
                    moved_disk = True
                    try:
                        file_size = int(target_path.stat().st_size)
                    except Exception:
                        file_size = int(fresh["file_size"] or 0)
                    ext = Path(target_name).suffix.lower()
                    rel_path = upload_relative_path(target_folder, target_name)
                    conn.execute(
                        """
                        UPDATE files
                        SET folder_path=?, rel_path=?, filename=?, ext=?, mime_type=?, file_size=?
                        WHERE id=?
                        """,
                        (
                            target_folder,
                            rel_path,
                            target_name,
                            ext,
                            guess_mime(target_name, ext),
                            file_size,
                            int(file_id),
                        ),
                    )
                    updated = conn.execute("SELECT * FROM files WHERE id=?", (int(file_id),)).fetchone()
                    conn.commit()
                except Exception:
                    if moved_disk:
                        try:
                            if target_path.exists() and not source_path.exists():
                                shutil.move(str(target_path), str(source_path))
                        except Exception:
                            pass
                    raise

            if updated is not None:
                moved_ids.append(int(file_id))
                moved_items.append(serialize_file_row(updated))
                target_folders.add(target_folder)
                try:
                    log_activity(
                        kind="upload",
                        action="auto-sort-presupported",
                        message="Fil flyttet til Presupported",
                        level="info",
                        folder_path=target_folder,
                        target=target_name,
                        actor=str(current_user.username or ""),
                        file_id=int(file_id),
                    )
                except Exception:
                    pass
        except Exception:
            skipped_count += 1

    return jsonify({
        "ok": True,
        "moved_count": len(moved_ids),
        "moved_ids": moved_ids,
        "items": moved_items,
        "target_folders": sorted(target_folders),
        "skipped_count": skipped_count,
    })


@app.route("/api/files/batch-delete", methods=["POST"])
@login_required
def api_files_batch_delete():
    body = request.get_json(silent=True) or {}
    raw_file_ids = body.get("file_ids")
    raw_folder_paths = body.get("folder_paths")

    file_ids: list[int] = []
    if isinstance(raw_file_ids, list):
        seen_file_ids: set[int] = set()
        for value in raw_file_ids:
            try:
                fid = int(value)
            except Exception:
                continue
            if fid <= 0 or fid in seen_file_ids:
                continue
            seen_file_ids.add(fid)
            file_ids.append(fid)

    folder_paths = _collapse_folder_prefixes(raw_folder_paths if isinstance(raw_folder_paths, list) else [])

    if not file_ids and not folder_paths:
        return jsonify({"ok": False, "error": "Ingen filer eller mapper valgt"}), 400

    for folder in folder_paths:
        if not permission_allows(permission_for_user_folder(current_user, folder), "manage"):
            return jsonify({"ok": False, "error": f"Ingen rettighed til mappe: {folder}"}), 403

    selected_rows: list[sqlite3.Row] = []
    with closing(get_conn()) as conn:
        if file_ids:
            placeholders = ",".join("?" for _ in file_ids)
            selected_rows.extend(
                conn.execute(
                    f"SELECT * FROM files WHERE id IN ({placeholders})",
                    tuple(file_ids),
                ).fetchall()
            )
        if folder_paths:
            folder_where, folder_params = _folder_clauses(folder_paths)
            selected_rows.extend(
                conn.execute(
                    f"SELECT * FROM files WHERE {folder_where}",
                    tuple(folder_params),
                ).fetchall()
            )

    rows_by_id: dict[int, sqlite3.Row] = {}
    for row in selected_rows:
        fid = int(row["id"])
        if fid in rows_by_id:
            continue
        if not user_can_access_file(current_user, row, "manage"):
            return jsonify({"ok": False, "error": "Ingen rettighed til at slette en eller flere filer"}), 403
        rows_by_id[fid] = row

    rows_to_delete = list(rows_by_id.values())
    file_ids_to_delete = sorted(rows_by_id.keys())

    removed_file_count = 0
    for row in rows_to_delete:
        try:
            path = file_disk_path(row)
            if path.exists() and path.is_file():
                path.unlink(missing_ok=True)
        except Exception:
            pass
        _remove_model_preview(row["id"])
        try:
            _safe_remove_thumbnail(str(row["thumb_rel"] or ""))
        except Exception:
            pass
        removed_file_count += 1

    removed_folder_count = 0
    for folder in folder_paths:
        try:
            _, abs_folder = folder_abs_path(folder)
            if abs_folder.exists() and abs_folder.is_dir():
                shutil.rmtree(abs_folder, ignore_errors=True)
        except Exception:
            pass
        removed_folder_count += 1

    with closing(get_conn()) as conn:
        if file_ids_to_delete:
            placeholders = ",".join("?" for _ in file_ids_to_delete)
            attachment_rows = conn.execute(
                f"SELECT rel_name FROM file_attachments WHERE file_id IN ({placeholders})",
                tuple(file_ids_to_delete),
            ).fetchall()
            for arow in attachment_rows:
                _safe_remove_attachment(str(arow["rel_name"] or ""))

            conn.execute(
                f"DELETE FROM print_ready_project_assets WHERE file_id IN ({placeholders})",
                tuple(file_ids_to_delete),
            )
            conn.execute(
                f"DELETE FROM files WHERE id IN ({placeholders})",
                tuple(file_ids_to_delete),
            )

        for folder in folder_paths:
            conn.execute(
                "DELETE FROM folders WHERE folder_path=? OR folder_path LIKE ?",
                (folder, f"{folder}/%"),
            )

        conn.commit()

    try:
        file_preview = ", ".join(str(r["filename"] or "") for r in rows_to_delete[:8] if str(r["filename"] or "").strip())
        folder_preview = ", ".join(folder_paths[:5])
        details = f"Slettede {removed_file_count} filer og {removed_folder_count} mapper."
        if file_preview:
            details += f" Filer: {file_preview}"
        if folder_preview:
            details += f" Mapper: {folder_preview}"
        log_activity(
            kind="delete",
            action="batch",
            message=details,
            level="info",
            folder_path=folder_paths[0] if folder_paths else "",
            target=f"{removed_file_count} filer / {removed_folder_count} mapper",
            actor=str(current_user.username or ""),
        )
    except Exception:
        pass

    return jsonify(
        {
            "ok": True,
            "removed_files": int(removed_file_count),
            "removed_folders": int(removed_folder_count),
        }
    )


@app.route("/api/files/<int:file_id>/attachments", methods=["GET", "POST"])
@login_required
def api_file_attachments(file_id: int):
    file_id_i = int(file_id)
    with closing(get_conn()) as conn:
        file_row = conn.execute("SELECT * FROM files WHERE id=?", (file_id_i,)).fetchone()
    if file_row is None:
        return jsonify({"ok": False, "error": "Filen findes ikke"}), 404

    if request.method == "GET":
        if not user_can_access_file(current_user, file_row, "view"):
            return jsonify({"ok": False, "error": "Ingen adgang"}), 403
        with closing(get_conn()) as conn:
            rows = conn.execute(
                """
                SELECT id, file_id, rel_name, original_name, mime_type, file_size, uploaded_by, uploaded_at
                FROM file_attachments
                WHERE file_id=?
                ORDER BY uploaded_at DESC, id DESC
                """,
                (file_id_i,),
            ).fetchall()
        items = [serialize_file_attachment_row(r) for r in rows]
        return jsonify({"ok": True, "items": items})

    if not user_can_access_file(current_user, file_row, "upload"):
        return jsonify({"ok": False, "error": "Ingen rettighed til at uploade billeder"}), 403

    uploads = request.files.getlist("images")
    if not uploads:
        uploads = [v for v in request.files.values() if v is not None]

    valid_uploads = [u for u in uploads if u and str(getattr(u, "filename", "") or "").strip()]
    if not valid_uploads:
        return jsonify({"ok": False, "error": "Ingen billeder modtaget"}), 400

    created_items: list[dict] = []
    skipped: list[str] = []
    with closing(get_conn()) as conn:
        for upload in valid_uploads:
            original_name = sanitize_filename(str(upload.filename or "billede"))
            mime_type = str(getattr(upload, "mimetype", "") or "").strip().lower()
            is_heic = _attachment_is_heic_upload(original_name, mime_type)
            if not mime_type.startswith("image/") and not is_heic:
                skipped.append(f"{original_name}: ikke et billede")
                continue

            ext = ".jpg" if is_heic else _attachment_ext_from_upload(original_name, mime_type)
            if not ext:
                skipped.append(f"{original_name}: filtype ikke understøttet")
                continue

            stored_name = original_name
            stored_mime_type = mime_type
            if is_heic:
                if not HEIC_CONVERSION_AVAILABLE:
                    skipped.append(f"{original_name}: HEIC-konvertering ikke tilgængelig på serveren")
                    continue
                stored_name = sanitize_filename(f"{Path(original_name).stem}.jpg")
                stored_mime_type = "image/jpeg"

            size_guess = _attachment_size_from_filestorage(upload)
            if size_guess > FILE_ATTACHMENT_MAX_BYTES:
                skipped.append(f"{original_name}: for stor fil")
                continue

            rel_name = f"{file_id_i}/{secrets.token_hex(16)}{ext}"
            try:
                abs_path = _attachment_abs_path_from_rel(rel_name)
            except Exception:
                skipped.append(f"{original_name}: ugyldig filsti")
                continue
            abs_path.parent.mkdir(parents=True, exist_ok=True)

            try:
                upload.stream.seek(0)
            except Exception:
                pass

            if is_heic:
                if not _attachment_save_heic_as_jpg(upload, abs_path):
                    skipped.append(f"{original_name}: kunne ikke konverteres fra HEIC")
                    try:
                        abs_path.unlink(missing_ok=True)
                    except Exception:
                        pass
                    continue
            else:
                upload.save(abs_path)

            try:
                file_size = int(abs_path.stat().st_size)
            except Exception:
                file_size = max(0, size_guess)

            if file_size > FILE_ATTACHMENT_MAX_BYTES:
                try:
                    abs_path.unlink(missing_ok=True)
                except Exception:
                    pass
                skipped.append(f"{original_name}: for stor fil")
                continue

            uploaded_at = now_iso()
            uploaded_by = str(current_user.username or "")
            cur = conn.execute(
                """
                INSERT INTO file_attachments(file_id, rel_name, original_name, mime_type, file_size, uploaded_by, uploaded_at)
                VALUES(?,?,?,?,?,?,?)
                """,
                (file_id_i, rel_name, stored_name, stored_mime_type, file_size, uploaded_by, uploaded_at),
            )
            row = conn.execute(
                """
                SELECT id, file_id, rel_name, original_name, mime_type, file_size, uploaded_by, uploaded_at
                FROM file_attachments WHERE id=?
                """,
                (int(cur.lastrowid),),
            ).fetchone()
            if row is not None:
                created_items.append(serialize_file_attachment_row(row))
        conn.commit()

    if not created_items:
        err = skipped[0] if skipped else "Ingen billeder blev uploadet"
        return jsonify({"ok": False, "error": err, "skipped": skipped}), 400

    return jsonify(
        {
            "ok": True,
            "created": len(created_items),
            "items": created_items,
            "skipped": skipped,
        }
    )


@app.route("/api/files/<int:file_id>/attachments/<int:attachment_id>/content", methods=["GET"])
@login_required
def api_file_attachment_content(file_id: int, attachment_id: int):
    file_id_i = int(file_id)
    attachment_id_i = int(attachment_id)
    with closing(get_conn()) as conn:
        file_row = conn.execute("SELECT * FROM files WHERE id=?", (file_id_i,)).fetchone()
        if file_row is None:
            return jsonify({"ok": False, "error": "Filen findes ikke"}), 404
        if not user_can_access_file(current_user, file_row, "view"):
            return jsonify({"ok": False, "error": "Ingen adgang"}), 403

        row = conn.execute(
            """
            SELECT id, file_id, rel_name, original_name, mime_type, file_size, uploaded_by, uploaded_at
            FROM file_attachments
            WHERE id=? AND file_id=?
            """,
            (attachment_id_i, file_id_i),
        ).fetchone()

    if row is None:
        return jsonify({"ok": False, "error": "Billedet findes ikke"}), 404

    rel_name = str(row["rel_name"] or "").strip()
    if not rel_name:
        return jsonify({"ok": False, "error": "Billedet mangler sti"}), 404
    try:
        path = _attachment_abs_path_from_rel(rel_name)
    except Exception:
        return jsonify({"ok": False, "error": "Ugyldig billedsti"}), 400
    if not path.exists() or not path.is_file():
        return jsonify({"ok": False, "error": "Billedet findes ikke på disk"}), 404

    as_download = parse_bool(request.args.get("download"))
    return send_file(
        path,
        mimetype=str(row["mime_type"] or "image/jpeg"),
        as_attachment=as_download,
        download_name=str(row["original_name"] or path.name),
    )


@app.route("/api/settings/dns", methods=["GET", "POST"])
@login_required
def api_settings_dns():
    if request.method == "GET":
        value = get_setting("external_base_url", "")
        return jsonify({"ok": True, "external_base_url": value})

    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin kan ændre DNS indstillinger"}), 403

    body = request.get_json(silent=True) or {}
    raw_value = str(body.get("external_base_url") or "").strip()
    if raw_value and not (
        raw_value.startswith("http://") or raw_value.startswith("https://")
    ):
        return jsonify({"ok": False, "error": "URL skal starte med http:// eller https://"}), 400
    value = raw_value.rstrip("/")
    set_setting("external_base_url", value)
    return jsonify({"ok": True, "external_base_url": value})


@app.route("/api/settings/sms", methods=["GET", "POST"])
@login_required
def api_settings_sms():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin kan se eller ændre SMS indstillinger"}), 403

    if request.method == "GET":
        settings_data = _load_sms_gateway_settings()
        return jsonify(
            {
                "ok": True,
                "enabled": bool(settings_data.get("enabled")),
                "sender": str(settings_data.get("sender") or ""),
                "token_configured": bool(settings_data.get("token_configured")),
                "token_preview": str(settings_data.get("token_preview") or ""),
                "encryption_active": bool(settings_data.get("encryption_active")),
            }
        )

    body = request.get_json(silent=True) or {}
    enabled = bool(parse_bool(body.get("enabled")))
    sender = str(body.get("sender") or "").strip()
    incoming_token = str(body.get("token") or "").strip()
    current_settings = _load_sms_gateway_settings()
    current_token_preview = str(current_settings.get("token_preview") or "").strip()
    if incoming_token and incoming_token == current_token_preview:
        incoming_token = ""
    current_token = str(current_settings.get("token") or "").strip()
    effective_token = incoming_token if incoming_token else current_token

    if sender and len(sender) > SMS_SENDER_MAX_LENGTH:
        return jsonify({"ok": False, "error": f"Afsender navn må maks være {SMS_SENDER_MAX_LENGTH} tegn"}), 400
    if enabled and not effective_token:
        return jsonify({"ok": False, "error": "Indsæt token før SMS kan aktiveres"}), 400
    if enabled and not sender:
        return jsonify({"ok": False, "error": "Indsæt afsender navn før SMS kan aktiveres"}), 400

    set_setting(SMS_SETTING_ENABLED_KEY, "1" if enabled else "0")
    if incoming_token:
        _store_sms_gateway_token(incoming_token)
    set_setting(SMS_SETTING_SENDER_KEY, sender)

    log_activity(
        kind="settings",
        action="sms-update",
        message=f"SMS gateway {'aktiveret' if enabled else 'deaktiveret'}",
        level="info",
        actor=str(current_user.username or ""),
        target="sms-gateway",
    )

    settings_data = _load_sms_gateway_settings()
    return jsonify(
        {
            "ok": True,
            "enabled": bool(settings_data.get("enabled")),
            "sender": str(settings_data.get("sender") or ""),
            "token_configured": bool(settings_data.get("token_configured")),
            "token_preview": str(settings_data.get("token_preview") or ""),
            "encryption_active": bool(settings_data.get("encryption_active")),
        }
    )


@app.route("/api/settings/sms/token", methods=["DELETE"])
@login_required
def api_settings_sms_token():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin kan nulstille SMS token"}), 403

    set_setting(SMS_SETTING_TOKEN_ENC_KEY, "")
    set_setting(SMS_SETTING_TOKEN_KEY, "")

    log_activity(
        kind="settings",
        action="sms-token-reset",
        message="SMS gateway token nulstillet",
        level="info",
        actor=str(current_user.username or ""),
        target="sms-gateway",
    )

    settings_data = _load_sms_gateway_settings()
    return jsonify(
        {
            "ok": True,
            "enabled": bool(settings_data.get("enabled")),
            "sender": str(settings_data.get("sender") or ""),
            "token_configured": bool(settings_data.get("token_configured")),
            "token_preview": str(settings_data.get("token_preview") or ""),
            "encryption_active": bool(settings_data.get("encryption_active")),
        }
    )


@app.route("/api/settings/sms/test", methods=["POST"])
@login_required
def api_settings_sms_test():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin kan sende test-SMS"}), 403

    body = request.get_json(silent=True) or {}
    recipient_raw = str(body.get("recipient") or "").strip()
    if not recipient_raw:
        return jsonify({"ok": False, "error": "Indtast modtager nummer"}), 400

    sender = str(body.get("sender") or "").strip()
    incoming_token = str(body.get("token") or "").strip()
    current_settings = _load_sms_gateway_settings()
    current_token_preview = str(current_settings.get("token_preview") or "").strip()
    if incoming_token and incoming_token == current_token_preview:
        incoming_token = ""

    if sender and len(sender) > SMS_SENDER_MAX_LENGTH:
        return jsonify({"ok": False, "error": f"Afsender navn må maks være {SMS_SENDER_MAX_LENGTH} tegn"}), 400

    recipient_e164 = recipient_raw if recipient_raw.startswith("+") else _sms_e164(DEFAULT_SMS_COUNTRY_CODE, recipient_raw)
    sms_text = "Fjord3D test-SMS. Hvis du modtager denne besked, virker GatewayAPI opsætningen."
    ok, error_text = _send_gateway_sms(
        message=sms_text,
        recipient_e164=recipient_e164,
        token_override=incoming_token,
        sender_override=sender,
        ignore_enabled=True,
    )

    log_activity(
        kind="sms",
        action="test-send" if ok else "test-error",
        message=("Test-SMS sendt" if ok else f"Test-SMS fejl: {error_text}"),
        level="info" if ok else "error",
        actor=str(current_user.username or ""),
        target=_sms_gateway_msisdn(recipient_e164),
    )

    if ok:
        return jsonify({"ok": True, "sent": True, "recipient": _sms_gateway_msisdn(recipient_e164)})
    return jsonify({"ok": False, "sent": False, "error": error_text or "Kunne ikke sende test-SMS"}), 400


@app.route("/api/settings/makerworld", methods=["GET", "POST"])
@login_required
def api_settings_makerworld():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin kan se eller ændre MakerWorld login"}), 403

    if request.method == "GET":
        settings_data = _load_makerworld_settings()
        return jsonify(
            {
                "ok": True,
                "username": str(settings_data.get("username") or ""),
                "password_configured": bool(settings_data.get("password_configured")),
                "password_preview": str(settings_data.get("password_preview") or ""),
                "encryption_active": bool(settings_data.get("encryption_active")),
            }
        )

    body = request.get_json(silent=True) or {}
    username = str(body.get("username") or "").strip()
    incoming_password = str(body.get("password") or "").strip()

    if not _makerworld_encryption_active():
        return jsonify({
            "ok": False,
            "error": "MakerWorld login kan kun gemmes krypteret. Sæt MAKERWORLD_CREDENTIALS_ENCRYPTION_KEY først.",
        }), 400

    if not username:
        return jsonify({"ok": False, "error": "Indtast MakerWorld brugernavn eller e-mail"}), 400

    set_setting(MAKERWORLD_SETTING_USERNAME_KEY, username)
    if incoming_password:
        try:
            _store_makerworld_password(incoming_password)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc) or "Kunne ikke gemme krypteret kodeord"}), 400

    log_activity(
        kind="settings",
        action="makerworld-update",
        message="MakerWorld login opdateret",
        level="info",
        actor=str(current_user.username or ""),
        target="makerworld",
    )

    settings_data = _load_makerworld_settings()
    return jsonify(
        {
            "ok": True,
            "username": str(settings_data.get("username") or ""),
            "password_configured": bool(settings_data.get("password_configured")),
            "password_preview": str(settings_data.get("password_preview") or ""),
            "encryption_active": bool(settings_data.get("encryption_active")),
        }
    )


@app.route("/api/settings/makerworld/password", methods=["DELETE"])
@login_required
def api_settings_makerworld_password_reset():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin kan nulstille MakerWorld kodeord"}), 403

    set_setting(MAKERWORLD_SETTING_PASSWORD_ENC_KEY, "")
    set_setting(MAKERWORLD_SETTING_PASSWORD_KEY, "")

    log_activity(
        kind="settings",
        action="makerworld-password-reset",
        message="MakerWorld kodeord nulstillet",
        level="info",
        actor=str(current_user.username or ""),
        target="makerworld",
    )

    settings_data = _load_makerworld_settings()
    return jsonify(
        {
            "ok": True,
            "username": str(settings_data.get("username") or ""),
            "password_configured": bool(settings_data.get("password_configured")),
            "password_preview": str(settings_data.get("password_preview") or ""),
            "encryption_active": bool(settings_data.get("encryption_active")),
        }
    )


@app.route("/api/settings/dns/effective", methods=["GET"])
@login_required
def api_settings_dns_effective():
    value = str(get_setting("external_base_url", "")).strip().rstrip("/")
    return jsonify(
        {
            "ok": True,
            "external_base_url": value,
            "configured": bool(value),
        }
    )


@app.route("/api/settings/slicer-profiles", methods=["GET", "POST", "DELETE"])
@login_required
def api_settings_slicer_profiles():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    dirs = _slicer_profile_dirs()

    def _payload(extra: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        profiles_data = _read_bambustudio_profiles()
        printer_bed_map = _load_slicer_printer_bed_map()
        printer_bed_hidden = _load_slicer_printer_bed_hidden()
        effective_profile_root = str(BAMBUSTUDIO_PROFILE_ROOT or "").strip()
        if not effective_profile_root:
            has_uploaded_profiles = bool(
                _list_slicer_profile_files(SLICER_PROFILE_PRINTER_DIR, _slicer_profile_allowed_exts("machine"))
                or _list_slicer_profile_files(SLICER_PROFILE_PRINT_SETTINGS_DIR, _slicer_profile_allowed_exts("process"))
                or _list_slicer_profile_files(SLICER_PROFILE_FILAMENT_DIR, _slicer_profile_allowed_exts("filament"))
            )
            if has_uploaded_profiles:
                effective_profile_root = str(SLICER_PROFILE_DIR)

        data: dict[str, Any] = {
            "ok": True,
            "items": {
                kind: _slicer_profile_meta(profile_dir, _slicer_profile_allowed_exts(kind))
                for kind, profile_dir in dirs.items()
            },
            "effective": {
                "config_path": _effective_bambustudio_config_path(),
                "load_settings": _effective_bambustudio_load_settings(),
                "load_filaments": _effective_bambustudio_load_filaments(),
                "profile_root": effective_profile_root,
            },
            "profiles": {
                "printers": profiles_data.get("printers", []),
                "printer_beds": profiles_data.get("printer_beds", {}),
            },
            "printer_bed_map": printer_bed_map,
            "printer_bed_hidden": printer_bed_hidden,
            "max_bytes": int(SLICER_PROFILE_MAX_BYTES),
        }
        if extra:
            data.update(extra)
        return data

    if request.method == "GET":
        return jsonify(_payload())

    if request.method == "DELETE":
        kind = str(request.args.get("kind") or "").strip().lower()
        if kind not in dirs:
            return jsonify({"ok": False, "error": "Ugyldig profiltype"}), 400

        target_dir = dirs[kind]
        allowed_exts = _slicer_profile_allowed_exts(kind)
        requested_name = str(request.args.get("filename") or "").strip()
        deleted_count = 0
        deleted_files: list[str] = []
        delete_mode = "all"

        try:
            if requested_name:
                delete_mode = "single"
                safe_name = sanitize_filename(requested_name)
                basename = Path(requested_name).name
                if not safe_name or safe_name != requested_name or basename != requested_name:
                    return jsonify({"ok": False, "error": "Ugyldigt filnavn"}), 400

                ext = Path(safe_name).suffix.lower()
                if allowed_exts and ext not in allowed_exts:
                    return jsonify({"ok": False, "error": "Filtype er ikke tilladt for denne profiltype"}), 400

                target_root = target_dir.resolve()
                target_file = (target_root / safe_name).resolve()
                if target_file.parent != target_root:
                    return jsonify({"ok": False, "error": "Ugyldig filsti"}), 400

                if target_file.exists() and target_file.is_file():
                    target_file.unlink(missing_ok=True)
                    deleted_count = 1
                    deleted_files.append(safe_name)
            else:
                for file_path in _list_slicer_profile_files(target_dir, allowed_exts):
                    file_path.unlink(missing_ok=True)
                    deleted_count += 1
                    if len(deleted_files) < 25:
                        deleted_files.append(file_path.name)
        except Exception as exc:
            return jsonify({"ok": False, "error": f"Kunne ikke slette profilfiler: {exc}"}), 500

        if deleted_count > 0:
            log_activity(
                kind="slice",
                action="config-delete",
                message=(
                    f"Slicer profil slettet ({kind}, {deleted_files[0]})"
                    if delete_mode == "single"
                    else f"Slicer profiler slettet ({kind}, {deleted_count} filer)"
                ),
                level="info",
                target=kind,
                actor=str(current_user.username or ""),
            )

        return jsonify(
            _payload(
                {
                    "deleted": deleted_count > 0,
                    "deleted_count": deleted_count,
                    "deleted_files": deleted_files,
                    "kind": kind,
                    "delete_mode": delete_mode,
                    "filename": requested_name,
                }
            )
        )

    json_body = request.get_json(silent=True) or {}
    if isinstance(json_body, dict) and (("printer_bed_map" in json_body) or ("printer_bed_hidden" in json_body)):
        try:
            if "printer_bed_map" in json_body:
                normalized_map = _save_slicer_printer_bed_map(json_body.get("printer_bed_map", {}))
            else:
                normalized_map = _load_slicer_printer_bed_map()
            if "printer_bed_hidden" in json_body:
                normalized_hidden = _save_slicer_printer_bed_hidden(json_body.get("printer_bed_hidden", []))
            else:
                normalized_hidden = _load_slicer_printer_bed_hidden()
        except Exception as exc:
            return jsonify({"ok": False, "error": f"Kunne ikke gemme printer-plade mapping: {exc}"}), 500

        log_activity(
            kind="slice",
            action="config-update",
            message=f"Printer-plade mapping opdateret ({len(normalized_map)} profiler, skjult {len(normalized_hidden)})",
            level="info",
            actor=str(current_user.username or ""),
        )
        return jsonify(
            _payload(
                {
                    "updated_printer_bed_map": True,
                    "mapping_count": len(normalized_map),
                    "hidden_count": len(normalized_hidden),
                }
            )
        )

    kind = str(request.form.get("kind") or "").strip().lower()
    if kind not in dirs:
        return jsonify({"ok": False, "error": "Ugyldig profiltype"}), 400

    uploads = [
        upload
        for upload in request.files.getlist("file")
        if str(getattr(upload, "filename", "") or "").strip()
    ]
    if not uploads:
        single_upload = request.files.get("file")
        if single_upload is not None and str(getattr(single_upload, "filename", "") or "").strip():
            uploads = [single_upload]

    if not uploads:
        return jsonify({"ok": False, "error": "Vælg en fil først"}), 400

    allowed_exts = _slicer_profile_allowed_exts(kind)
    validated: list[tuple[Any, str, str, Optional[bytes]]] = []
    used_target_names: set[str] = set()

    for upload in uploads:
        original_name = sanitize_filename(str(upload.filename or "profil"))
        if not original_name:
            return jsonify({"ok": False, "error": "Ugyldigt filnavn"}), 400

        ext = Path(original_name).suffix.lower()
        if allowed_exts and ext not in allowed_exts:
            if kind in {"machine", "process", "filament"}:
                return jsonify({"ok": False, "error": "Denne profiltype skal uploades som JSON"}), 400
            return jsonify({"ok": False, "error": "Config-fil skal være .ini/.cfg/.conf/.txt"}), 400

        size_guess = _attachment_size_from_filestorage(upload)
        if size_guess > SLICER_PROFILE_MAX_BYTES:
            return jsonify({"ok": False, "error": f"Filen '{original_name}' er for stor (maks {SLICER_PROFILE_MAX_BYTES} bytes)"}), 400

        target_name = original_name
        normalized_bytes: Optional[bytes] = None
        if kind in {"machine", "process", "filament"}:
            payload = _read_upload_json_payload(upload)
            if payload is None:
                return jsonify({"ok": False, "error": f"Ugyldig JSON profil: {original_name}"}), 400

            extracted_name = _extract_slicer_profile_name_from_payload(payload, kind)
            parsed_name = _json_profile_filename_from_payload_name(extracted_name)
            if parsed_name:
                target_name = parsed_name

            normalized_bytes = _normalize_uploaded_profile_json_bytes(payload, kind)
            if len(normalized_bytes) > SLICER_PROFILE_MAX_BYTES:
                return jsonify({"ok": False, "error": f"Filen '{original_name}' er for stor (maks {SLICER_PROFILE_MAX_BYTES} bytes)"}), 400

        target_name = _dedupe_filename_for_request(target_name, used_target_names)
        validated.append((upload, original_name, target_name, normalized_bytes))

    target_dir = dirs[kind]
    target_dir.mkdir(parents=True, exist_ok=True)
    saved_names: list[str] = []

    for upload, original_name, target_name, normalized_bytes in validated:
        target = target_dir / target_name
        temp_target = target.with_suffix(f"{target.suffix}.tmp")

        try:
            if normalized_bytes is not None:
                with temp_target.open("wb") as fh:
                    fh.write(normalized_bytes)
            else:
                upload.save(temp_target)
            file_size = max(0, int(temp_target.stat().st_size)) if temp_target.exists() else 0
            if file_size <= 0:
                try:
                    temp_target.unlink(missing_ok=True)
                except Exception:
                    pass
                return jsonify({"ok": False, "error": f"Uploadet fil er tom: {original_name}"}), 400
            if file_size > SLICER_PROFILE_MAX_BYTES:
                try:
                    temp_target.unlink(missing_ok=True)
                except Exception:
                    pass
                return jsonify({"ok": False, "error": f"Filen '{original_name}' er for stor (maks {SLICER_PROFILE_MAX_BYTES} bytes)"}), 400
            temp_target.replace(target)
            saved_names.append(target_name)
        except Exception as exc:
            try:
                temp_target.unlink(missing_ok=True)
            except Exception:
                pass
            return jsonify({"ok": False, "error": f"Kunne ikke gemme profil '{original_name}': {exc}"}), 500

    log_activity(
        kind="slice",
        action="config-upload",
        message=f"Slicer profiler uploadet ({kind}, {len(saved_names)} filer)",
        level="info",
        target=kind,
        actor=str(current_user.username or ""),
    )

    return jsonify(
        _payload(
            {
                "uploaded": True,
                "uploaded_count": len(saved_names),
                "uploaded_files": saved_names[:25],
                "kind": kind,
            }
        )
    )

@app.route("/api/admin/tracking/extract-label", methods=["POST"])
@login_required
def api_admin_tracking_extract_label():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    upload = request.files.get("label_pdf") or request.files.get("file")
    if upload is None:
        return jsonify({"ok": False, "error": "Vælg en pakkelabel i PDF-format"}), 400

    filename = sanitize_filename(str(getattr(upload, "filename", "") or "").strip())
    if filename and Path(filename).suffix.lower() != ".pdf":
        _cleanup_upload_temp_file(upload)
        return jsonify({"ok": False, "error": "Kun PDF-filer kan bruges til udtræk"}), 400

    raw_pdf = b""
    try:
        raw_pdf = bytes(upload.read(TRACKING_LABEL_PDF_MAX_BYTES + 1) or b"")
    finally:
        _cleanup_upload_temp_file(upload)

    if not raw_pdf:
        return jsonify({"ok": False, "error": "PDF-filen er tom"}), 400
    if len(raw_pdf) > TRACKING_LABEL_PDF_MAX_BYTES:
        return jsonify(
            {
                "ok": False,
                "error": f"PDF-filen er for stor (maks {TRACKING_LABEL_PDF_MAX_BYTES} bytes)",
            }
        ), 400

    try:
        tracking_number = _extract_tracking_number_from_label_pdf(raw_pdf)
    except ValueError as exc:
        log_activity(
            kind="tracking",
            action="extract-label-failed",
            message=f"Pakkenummer kunne ikke udtrækkes fra label-PDF: {str(exc)[:220]}",
            level="warn",
            actor=str(current_user.username or ""),
        )
        return jsonify({"ok": False, "error": str(exc)}), 400
    except RuntimeError as exc:
        log_activity(
            kind="tracking",
            action="extract-label-failed",
            message=f"Label-PDF udtræk utilgængeligt: {str(exc)[:220]}",
            level="error",
            actor=str(current_user.username or ""),
        )
        return jsonify({"ok": False, "error": str(exc)}), 500
    except Exception as exc:
        log_activity(
            kind="tracking",
            action="extract-label-failed",
            message=f"Fejl ved label-PDF udtræk: {str(exc)[:220]}",
            level="error",
            actor=str(current_user.username or ""),
        )
        return jsonify({"ok": False, "error": "Kunne ikke udtrække pakkenummer fra PDF"}), 500
    finally:
        # Best effort cleanup: release references immediately after extraction.
        raw_pdf = b""

    masked = tracking_number
    if len(masked) > 10:
        masked = f"{masked[:4]}...{masked[-4:]}"
    log_activity(
        kind="tracking",
        action="extract-label",
        message=f"Pakkenummer udtrukket fra label-PDF: {masked}",
        level="info",
        target=masked,
        actor=str(current_user.username or ""),
    )

    return jsonify({"ok": True, "tracking_number": tracking_number})


@app.route("/api/tracking", methods=["GET"])
@login_required
def api_tracking_list_for_user():
    username = str(current_user.username or "").strip()
    with closing(get_conn()) as conn:
        rows = conn.execute(
            """
            SELECT *
            FROM tracking_shipments
            WHERE lower(trim(COALESCE(target_username, ''))) = lower(trim(?))
            ORDER BY id DESC
            """,
            (username,),
        ).fetchall()
    return jsonify({"ok": True, "items": [_tracking_row_to_dict(row) for row in rows]})


@app.route("/api/admin/tracking", methods=["GET", "POST"])
@login_required
def api_admin_tracking():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    if request.method == "GET":
        with closing(get_conn()) as conn:
            rows = conn.execute(
                """
                SELECT *
                FROM tracking_shipments
                ORDER BY id DESC
                """
            ).fetchall()
        return jsonify({"ok": True, "items": [_tracking_row_to_dict(row) for row in rows]})

    body = request.get_json(silent=True) or {}
    raw_tracking_number = str(body.get("tracking_number") or body.get("number") or "").strip()
    raw_target_username = str(body.get("target_username") or body.get("owner_username") or body.get("username") or "").strip()
    try:
        tracking_number = normalize_tracking_number(raw_tracking_number)
    except ValueError as exc:
        log_activity(
            kind="tracking",
            action="create-failed",
            message=f"Tracking kunne ikke tilføjes - ugyldigt nummer: {str(exc)}",
            level="warn",
            target=raw_tracking_number[:90],
            actor=str(current_user.username or ""),
        )
        return jsonify({"ok": False, "error": str(exc)}), 400

    now = now_iso()
    try:
        with closing(get_conn()) as conn:
            target_username = ""
            if raw_target_username:
                user_row = conn.execute(
                    "SELECT username FROM users WHERE lower(username)=lower(?) LIMIT 1",
                    (raw_target_username,),
                ).fetchone()
                if user_row is None:
                    log_activity(
                        kind="tracking",
                        action="create-failed",
                        message=f"Tracking kunne ikke tilføjes - bruger findes ikke: {raw_target_username}",
                        level="warn",
                        target=tracking_number,
                        actor=str(current_user.username or ""),
                    )
                    return jsonify({"ok": False, "error": "Bruger findes ikke"}), 400
                target_username = str(user_row["username"] or "").strip()

            existing = conn.execute(
                "SELECT id FROM tracking_shipments WHERE tracking_number=?",
                (tracking_number,),
            ).fetchone()
            if existing is not None:
                log_activity(
                    kind="tracking",
                    action="create-failed",
                    message=f"Tracking kunne ikke tilføjes - nummer findes allerede: {tracking_number}",
                    level="warn",
                    target=tracking_number,
                    actor=str(current_user.username or ""),
                )
                return jsonify({"ok": False, "error": "Trackingnummer findes allerede"}), 409
            cur = conn.execute(
                """
                INSERT INTO tracking_shipments(
                    carrier, tracking_number, status, target_username, created_by, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                ("bring", tracking_number, "Afventer opdatering", target_username, str(current_user.username or ""), now, now),
            )
            tracking_id = int(cur.lastrowid)
            conn.commit()

        item = refresh_tracking_shipment(tracking_id)
        message, level = _tracking_log_message("Tracking tilføjet og scannet", item)
        log_activity(
            kind="tracking",
            action="create",
            message=message,
            level=level,
            target=tracking_number,
            actor=str(current_user.username or ""),
        )
        return jsonify({"ok": True, "item": item})
    except sqlite3.IntegrityError:
        log_activity(
            kind="tracking",
            action="create-failed",
            message=f"Tracking kunne ikke tilføjes - nummer findes allerede: {tracking_number}",
            level="warn",
            target=tracking_number,
            actor=str(current_user.username or ""),
        )
        return jsonify({"ok": False, "error": "Trackingnummer findes allerede"}), 409
    except Exception as exc:
        log_activity(
            kind="tracking",
            action="create-failed",
            message=f"Tracking kunne ikke tilføjes: {tracking_number} - {str(exc)[:240]}",
            level="error",
            target=tracking_number,
            actor=str(current_user.username or ""),
        )
        return jsonify({"ok": False, "error": f"Kunne ikke tilføje tracking: {exc}"}), 500


@app.route("/api/admin/tracking/<int:tracking_id>/refresh", methods=["POST"])
@login_required
def api_admin_tracking_refresh(tracking_id: int):
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403
    try:
        item = refresh_tracking_shipment(int(tracking_id))
        message, level = _tracking_log_message("Tracking scannet/opdateret", item)
        log_activity(
            kind="tracking",
            action="refresh",
            message=message,
            level=level,
            target=str(item.get("tracking_number") or ""),
            actor=str(current_user.username or ""),
        )
        return jsonify({"ok": True, "item": item})
    except LookupError:
        log_activity(
            kind="tracking",
            action="refresh-failed",
            message=f"Tracking kunne ikke scannes/opdateres - id findes ikke: {int(tracking_id)}",
            level="warn",
            target=str(int(tracking_id)),
            actor=str(current_user.username or ""),
        )
        return jsonify({"ok": False, "error": "Tracking findes ikke"}), 404
    except Exception as exc:
        log_activity(
            kind="tracking",
            action="refresh-failed",
            message=f"Tracking kunne ikke scannes/opdateres: id {int(tracking_id)} - {str(exc)[:240]}",
            level="error",
            target=str(int(tracking_id)),
            actor=str(current_user.username or ""),
        )
        return jsonify({"ok": False, "error": f"Kunne ikke opdatere tracking: {exc}"}), 500


@app.route("/api/admin/tracking/<int:tracking_id>/assign-user", methods=["POST"])
@login_required
def api_admin_tracking_assign_user(tracking_id: int):
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    body = request.get_json(silent=True) or {}
    raw_target_username = str(body.get("target_username") or body.get("username") or "").strip()

    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT * FROM tracking_shipments WHERE id=?",
            (int(tracking_id),),
        ).fetchone()
        if row is None:
            log_activity(
                kind="tracking",
                action="assign-user-failed",
                message=f"Tracking-bruger kunne ikke sættes - id findes ikke: {int(tracking_id)}",
                level="warn",
                target=str(int(tracking_id)),
                actor=str(current_user.username or ""),
            )
            return jsonify({"ok": False, "error": "Tracking findes ikke"}), 404

        target_username = ""
        if raw_target_username:
            user_row = conn.execute(
                "SELECT username FROM users WHERE lower(username)=lower(?) LIMIT 1",
                (raw_target_username,),
            ).fetchone()
            if user_row is None:
                log_activity(
                    kind="tracking",
                    action="assign-user-failed",
                    message=f"Tracking-bruger kunne ikke sættes - bruger findes ikke: {raw_target_username}",
                    level="warn",
                    target=str(row["tracking_number"] or ""),
                    actor=str(current_user.username or ""),
                )
                return jsonify({"ok": False, "error": "Bruger findes ikke"}), 400
            target_username = str(user_row["username"] or "").strip()

        conn.execute(
            "UPDATE tracking_shipments SET target_username=?, updated_at=? WHERE id=?",
            (target_username, now_iso(), int(tracking_id)),
        )
        updated_row = conn.execute(
            "SELECT * FROM tracking_shipments WHERE id=?",
            (int(tracking_id),),
        ).fetchone()
        conn.commit()

    tracking_number = str((updated_row["tracking_number"] if updated_row is not None else row["tracking_number"]) or "")
    assigned_text = target_username or "(ingen)"
    log_activity(
        kind="tracking",
        action="assign-user",
        message=f"Tracking-bruger opdateret: {tracking_number} -> {assigned_text}",
        level="info",
        target=tracking_number,
        actor=str(current_user.username or ""),
    )

    return jsonify({"ok": True, "item": _tracking_row_to_dict(updated_row if updated_row is not None else row)})


@app.route("/api/admin/tracking/<int:tracking_id>/share", methods=["POST"])
@login_required
def api_admin_tracking_share(tracking_id: int):
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT id, tracking_number FROM tracking_shipments WHERE id=?",
            (int(tracking_id),),
        ).fetchone()
    if row is None:
        log_activity(
            kind="tracking",
            action="share-failed",
            message=f"Tracking-link kunne ikke oprettes - id findes ikke: {int(tracking_id)}",
            level="warn",
            target=str(int(tracking_id)),
            actor=str(current_user.username or ""),
        )
        return jsonify({"ok": False, "error": "Tracking findes ikke"}), 404

    tracking_number = str(row["tracking_number"] or "")
    try:
        token, link = _create_or_get_tracking_share_link(
            int(tracking_id),
            actor=str(current_user.username or ""),
        )
    except Exception as exc:
        log_activity(
            kind="tracking",
            action="share-failed",
            message=f"Tracking-link kunne ikke oprettes: {tracking_number} - {str(exc)[:240]}",
            level="error",
            target=tracking_number,
            actor=str(current_user.username or ""),
        )
        return jsonify({"ok": False, "error": f"Kunne ikke oprette tracking-link: {exc}"}), 500

    log_activity(
        kind="tracking",
        action="share",
        message=f"Tracking-link klar: {tracking_number}",
        level="info",
        target=tracking_number,
        actor=str(current_user.username or ""),
    )
    return jsonify({"ok": True, "token": token, "link": link})


@app.route("/api/admin/tracking/<int:tracking_id>", methods=["DELETE"])
@login_required
def api_admin_tracking_delete(tracking_id: int):
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT tracking_number FROM tracking_shipments WHERE id=?",
            (int(tracking_id),),
        ).fetchone()
        if row is None:
            log_activity(
                kind="tracking",
                action="delete-failed",
                message=f"Tracking kunne ikke slettes - id findes ikke: {int(tracking_id)}",
                level="warn",
                target=str(int(tracking_id)),
                actor=str(current_user.username or ""),
            )
            return jsonify({"ok": False, "error": "Tracking findes ikke"}), 404
        tracking_number = str(row["tracking_number"] or "")
        conn.execute("DELETE FROM tracking_share_links WHERE tracking_id=?", (int(tracking_id),))
        conn.execute("DELETE FROM tracking_shipments WHERE id=?", (int(tracking_id),))
        conn.commit()

    log_activity(
        kind="tracking",
        action="delete",
        message=f"Tracking slettet: {tracking_number}",
        level="info",
        target=tracking_number,
        actor=str(current_user.username or ""),
    )
    return jsonify({"ok": True})


@app.route("/tracking/<token>", methods=["GET"])
def public_tracking_page(token: str):
    return render_template("shared_tracking.html", token=token)


@app.route("/api/tracking-share/<token>", methods=["GET"])
def api_tracking_share_info(token: str):
    row = _resolve_tracking_share(token)
    if row is None:
        return jsonify({"ok": False, "error": "Tracking-link er ugyldigt eller slettet"}), 404

    _touch_tracking_share_used(int(row["share_id"] or 0))
    return jsonify({"ok": True, "item": _tracking_share_row_to_dict(row)})


@app.route("/api/tracking-share/<token>/translate", methods=["POST"])
def api_tracking_share_translate(token: str):
    row = _resolve_tracking_share(token)
    if row is None:
        return jsonify({"ok": False, "error": "Tracking-link er ugyldigt eller slettet"}), 404

    body = request.get_json(silent=True) or {}
    target_lang = _normalize_tracking_share_translate_lang(body.get("target_lang"))
    raw_texts = body.get("texts")

    if not isinstance(raw_texts, list):
        return jsonify({"ok": False, "error": "Ugyldigt translate payload"}), 400
    if len(raw_texts) > TRACKING_SHARE_TRANSLATE_MAX_TEXTS:
        return jsonify({"ok": False, "error": f"For mange tekster (maks {TRACKING_SHARE_TRANSLATE_MAX_TEXTS})"}), 400

    cleaned_texts: list[str] = []
    total_chars = 0
    for raw in raw_texts:
        text = _normalize_tracking_share_translate_text(raw)
        cleaned_texts.append(text)
        total_chars += len(text)
        if total_chars > TRACKING_SHARE_TRANSLATE_MAX_TOTAL_CHARS:
            return jsonify({"ok": False, "error": "Translate payload er for stort"}), 400

    translated_texts = _translate_tracking_share_texts(cleaned_texts, target_lang)
    _touch_tracking_share_used(int(row["share_id"] or 0))

    items = [
        {
            "source": cleaned_texts[idx],
            "translated": str(translated_texts[idx] if idx < len(translated_texts) else cleaned_texts[idx]),
        }
        for idx in range(len(cleaned_texts))
    ]
    return jsonify({"ok": True, "target_lang": target_lang, "items": items})


@app.route("/api/tracking-share/<token>/refresh", methods=["POST"])
def api_tracking_share_refresh(token: str):
    row = _resolve_tracking_share(token)
    if row is None:
        return jsonify({"ok": False, "error": "Tracking-link er ugyldigt eller slettet"}), 404

    tracking_id = int(row["id"])
    share_id = int(row["share_id"] or 0)
    try:
        item = refresh_tracking_shipment(tracking_id)
        _touch_tracking_share_used(share_id)
        message, level = _tracking_log_message("Tracking opdateret via delt link", item)
        log_activity(
            kind="tracking",
            action="public-refresh",
            message=message,
            level=level,
            target=str(item.get("tracking_number") or ""),
            actor="tracking-share",
        )
        return jsonify({"ok": True, "item": item})
    except LookupError:
        return jsonify({"ok": False, "error": "Tracking findes ikke længere"}), 404
    except Exception as exc:
        log_activity(
            kind="tracking",
            action="public-refresh-failed",
            message=f"Tracking kunne ikke opdateres via delt link: id {tracking_id} - {str(exc)[:240]}",
            level="error",
            target=str(tracking_id),
            actor="tracking-share",
        )
        return jsonify({"ok": False, "error": f"Kunne ikke opdatere tracking: {exc}"}), 500


@app.route("/api/admin/profile-signup/links", methods=["GET", "POST"])
@login_required
def api_admin_profile_signup_links():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    if request.method == "GET":
        with closing(get_conn()) as conn:
            rows = conn.execute(
                """
                SELECT *
                FROM profile_signup_links
                WHERE revoked=0
                ORDER BY id DESC
                """
            ).fetchall()
        return jsonify({"ok": True, "items": [_profile_signup_link_row_to_dict(row) for row in rows]})

    now = now_iso()
    for _ in range(5):
        token = secrets.token_urlsafe(24)
        try:
            with closing(get_conn()) as conn:
                cur = conn.execute(
                    """
                    INSERT INTO profile_signup_links(
                        token_hash, token_plain, revoked,
                        created_by_user_id, created_by, created_at
                    ) VALUES (?, ?, 0, ?, ?, ?)
                    """,
                    (
                        token_digest(token),
                        token,
                        int(current_user.id),
                        str(current_user.username or ""),
                        now,
                    ),
                )
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM profile_signup_links WHERE id=?",
                    (int(cur.lastrowid),),
                ).fetchone()
            log_activity(
                kind="user",
                action="signup-link-create",
                message="Oprettelseslink genereret",
                level="info",
                actor=str(current_user.username or ""),
                target=str(int(row["id"]) if row is not None else ""),
            )
            return jsonify({"ok": True, "item": _profile_signup_link_row_to_dict(row)})
        except sqlite3.IntegrityError:
            continue
    return jsonify({"ok": False, "error": "Kunne ikke oprette unikt link"}), 500


@app.route("/api/admin/profile-signup/links/<int:link_id>", methods=["DELETE"])
@login_required
def api_admin_profile_signup_link_delete(link_id: int):
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT id FROM profile_signup_links WHERE id=? AND revoked=0",
            (int(link_id),),
        ).fetchone()
        if row is None:
            return jsonify({"ok": False, "error": "Link findes ikke"}), 404
        conn.execute(
            "UPDATE profile_signup_links SET revoked=1 WHERE id=?",
            (int(link_id),),
        )
        conn.commit()

    log_activity(
        kind="user",
        action="signup-link-revoke",
        message=f"Oprettelseslink fjernet: {int(link_id)}",
        level="info",
        actor=str(current_user.username or ""),
        target=str(int(link_id)),
    )
    return jsonify({"ok": True})


@app.route("/api/admin/profile-signup/requests", methods=["GET"])
@login_required
def api_admin_profile_signup_requests():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403
    with closing(get_conn()) as conn:
        rows = conn.execute(
            """
            SELECT *
            FROM profile_signup_requests
            WHERE status='pending'
            ORDER BY id DESC
            """
        ).fetchall()
    return jsonify({"ok": True, "items": [_profile_signup_request_row_to_dict(row) for row in rows]})


@app.route("/api/admin/profile-signup/requests/<int:request_id>/approve", methods=["POST"])
@login_required
def api_admin_profile_signup_request_approve(request_id: int):
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    now = now_iso()
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT * FROM profile_signup_requests WHERE id=? AND status='pending'",
            (int(request_id),),
        ).fetchone()
        if row is None:
            return jsonify({"ok": False, "error": "Oprettelsen findes ikke eller er allerede behandlet"}), 404

        username = normalize_username(str(row["username"] or ""))
        existing_user = conn.execute(
            "SELECT id FROM users WHERE lower(username)=lower(?) LIMIT 1",
            (username,),
        ).fetchone()
        if existing_user is not None:
            return jsonify({"ok": False, "error": "Brugernavnet findes allerede"}), 409

        conn.execute(
            """
            UPDATE profile_signup_requests
            SET status='approved', decided_by_user_id=?, decided_by=?, decided_at=?
            WHERE id=?
            """,
            (int(current_user.id), str(current_user.username or ""), now, int(request_id)),
        )
        conn.commit()

    try:
        user_id = create_user_with_password_hash(
            username,
            str(row["password_hash"] or ""),
            role="user",
            first_name=str(row["first_name"] or ""),
            last_initial=str(row["last_initial"] or ""),
            language=normalize_user_language(_row_value(row, "language", DEFAULT_USER_LANGUAGE)),
            require_name=True,
        )
    except sqlite3.IntegrityError:
        with closing(get_conn()) as conn:
            conn.execute(
                "UPDATE profile_signup_requests SET status='pending', decided_by_user_id=NULL, decided_by=NULL, decided_at=NULL WHERE id=?",
                (int(request_id),),
            )
            conn.commit()
        return jsonify({"ok": False, "error": "Brugernavnet findes allerede"}), 409
    except Exception as exc:
        with closing(get_conn()) as conn:
            conn.execute(
                "UPDATE profile_signup_requests SET status='pending', decided_by_user_id=NULL, decided_by=NULL, decided_at=NULL WHERE id=?",
                (int(request_id),),
            )
            conn.commit()
        return jsonify({"ok": False, "error": f"Kunne ikke godkende oprettelsen: {exc}"}), 500

    user = get_user_by_id(user_id)
    with closing(get_conn()) as conn:
        conn.execute(
            "UPDATE profile_signup_requests SET password_hash='' WHERE id=? AND status='approved'",
            (int(request_id),),
        )
        conn.commit()

    log_activity(
        kind="user",
        action="signup-request-approve",
        message=f"Brugeroprettelse godkendt: {username}",
        level="info",
        actor=str(current_user.username or ""),
        target=username,
    )
    return jsonify(
        {
            "ok": True,
            "item": {
                "id": int(user_id),
                "username": str(user.username if user else username),
                "first_name": str(user.first_name if user else row["first_name"]),
                "last_initial": str(user.last_initial if user else row["last_initial"]),
                "language": normalize_user_language(user.language if user else _row_value(row, "language", DEFAULT_USER_LANGUAGE)),
                "language_label": user_language_label(user.language if user else _row_value(row, "language", DEFAULT_USER_LANGUAGE)),
                "display_name": user_display_name(
                    user.first_name if user else row["first_name"],
                    user.last_initial if user else row["last_initial"],
                    user.username if user else username,
                ),
                "role": str(user.role if user else "user"),
                "home_folder": str(user.home_folder if user else ""),
            },
        }
    )


@app.route("/api/admin/profile-signup/requests/<int:request_id>/cancel", methods=["POST"])
@login_required
def api_admin_profile_signup_request_cancel(request_id: int):
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT * FROM profile_signup_requests WHERE id=? AND status='pending'",
            (int(request_id),),
        ).fetchone()
        if row is None:
            return jsonify({"ok": False, "error": "Oprettelsen findes ikke eller er allerede behandlet"}), 404
        conn.execute(
            """
            UPDATE profile_signup_requests
            SET status='cancelled', password_hash='', decided_by_user_id=?, decided_by=?, decided_at=?
            WHERE id=?
            """,
            (int(current_user.id), str(current_user.username or ""), now_iso(), int(request_id)),
        )
        conn.commit()

    username = str(row["username"] or "")
    log_activity(
        kind="user",
        action="signup-request-cancel",
        message=f"Brugeroprettelse annulleret: {username}",
        level="info",
        actor=str(current_user.username or ""),
        target=username,
    )
    return jsonify({"ok": True})


def serialize_admin_user_row(row: sqlite3.Row) -> dict[str, Any]:
    user_id = int(row["id"])
    onboarding_seen = bool(int(_row_value(row, "app_onboarding_seen_v1", 0) or 0))
    onboarding_enabled_raw = _row_value(row, "app_onboarding_enabled", 1)
    onboarding_enabled = bool(int(onboarding_enabled_raw if onboarding_enabled_raw is not None else 1))
    return {
        "id": user_id,
        "username": str(row["username"]),
        "first_name": str(row["first_name"] or ""),
        "last_initial": str(row["last_initial"] or ""),
        "language": normalize_user_language(_row_value(row, "language", DEFAULT_USER_LANGUAGE)),
        "language_label": user_language_label(_row_value(row, "language", DEFAULT_USER_LANGUAGE)),
        "display_name": user_display_name(row["first_name"], row["last_initial"], row["username"]),
        "role": str(row["role"] or "user"),
        "home_folder": str(row["home_folder"] or ""),
        "created_at": str(row["created_at"] or ""),
        "app_onboarding_seen_v1": onboarding_seen,
        "app_onboarding_enabled": onboarding_enabled,
        "app_onboarding_forced": bool(onboarding_enabled and not onboarding_seen),
        "is_current_user": user_id == int(current_user.id),
    }


@app.route("/api/admin/users", methods=["GET", "POST"])
@login_required
def api_admin_users():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403
    if _fjordhub_managed():
        return _api_admin_users_managed()

    if request.method == "GET":
        with closing(get_conn()) as conn:
            rows = conn.execute(
                """
                SELECT id, username, first_name, last_initial, language, role, home_folder, created_at,
                       app_onboarding_seen_v1, app_onboarding_enabled
                FROM users
                ORDER BY id
                """
            ).fetchall()
        return jsonify(
            {
                "ok": True,
                "items": [serialize_admin_user_row(r) for r in rows],
            }
        )

    body = request.get_json(silent=True) or {}
    first_name = str(body.get("first_name") or "").strip()
    last_name = str(body.get("last_name") or "").strip()
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    password2 = str(body.get("password2") or "")
    role = str(body.get("role") or "user").strip().lower()
    language = normalize_user_language(body.get("language"))

    if password != password2:
        return jsonify({"ok": False, "error": "Adgangskoderne matcher ikke"}), 400

    try:
        user_id = create_user(
            username,
            password,
            role,
            first_name=first_name,
            last_name=last_name,
            language=language,
            require_name=True,
        )
        with closing(get_conn()) as conn:
            user_row = conn.execute(
                """
                SELECT id, username, first_name, last_initial, language, role, home_folder, created_at,
                       app_onboarding_seen_v1, app_onboarding_enabled
                FROM users
                WHERE id=?
                """,
                (int(user_id),),
            ).fetchone()
        _hub_sync_user(username, role)
        return jsonify(
            {
                "ok": True,
                "item": serialize_admin_user_row(user_row) if user_row is not None else None,
            }
        )
    except sqlite3.IntegrityError:
        return jsonify({"ok": False, "error": "Brugernavn findes allerede"}), 409
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Kunne ikke oprette bruger: {exc}"}), 500


# ── FjordHub integration ──────────────────────────────────────────────────────

_FJORDHUB_API_KEY = os.getenv("FJORDHUB_API_KEY", "")
_FJORDHUB_URL = os.getenv("FJORDHUB_URL", "")
_FJORDHUB_APP_ID = os.getenv("FJORDHUB_APP_ID", "fjord3d")


def _fjordhub_managed() -> bool:
    return bool(_FJORDHUB_URL and _FJORDHUB_API_KEY and _FJORDHUB_APP_ID)


def _hub_authorized() -> bool:
    if not _FJORDHUB_API_KEY:
        return False
    return request.headers.get("X-Hub-Key") == _FJORDHUB_API_KEY


def _hub_api(path: str, payload: Optional[dict] = None, method: str = "POST") -> dict:
    if not _fjordhub_managed():
        return {"ok": False, "error": "FjordHub integration er ikke aktiv."}
    data = dict(payload or {})
    data.setdefault("app_id", _FJORDHUB_APP_ID)
    url = f"{_FJORDHUB_URL.rstrip('/')}{path}"
    body = None
    if method.upper() == "GET":
        url = f"{url}?{urllib_parse.urlencode(data)}"
    else:
        body = json.dumps(data).encode("utf-8")
    req = urllib_request.Request(url, data=body, method=method.upper())
    req.add_header("X-Hub-Key", _FJORDHUB_API_KEY)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib_request.urlopen(req, timeout=6) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except urllib_error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode("utf-8") or "{}")
        except Exception:
            return {"ok": False, "error": f"FjordHub svarede HTTP {exc.code}"}
    except Exception as exc:
        return {"ok": False, "error": f"Kunne ikke kontakte FjordHub: {exc}"}


def _hub_authenticate(username: str, password: str) -> Optional[dict]:
    result = _hub_api(
        "/api/hub/apps/authenticate",
        {"username": username, "password": password, "first_login_email": request.form.get("first_login_email", ""), "first_login_password": request.form.get("first_login_password", ""), "first_login_password_confirm": request.form.get("first_login_password_confirm", "")},
    )
    user = result.get("user")
    return user if result.get("ok") and isinstance(user, dict) else None


def _hub_change_password(username: str, current_password: str, new_password: str) -> dict:
    return _hub_api(
        "/api/hub/apps/change-password",
        {"username": username, "current_password": current_password, "new_password": new_password},
    )


def _hub_user_is_admin(hub_user: dict) -> bool:
    app_role = str((hub_user or {}).get("role") or "user").strip().lower()
    hub_role = str((hub_user or {}).get("hub_role") or app_role).strip().lower()
    return app_role == "admin" or hub_role == "admin"


def _hub_list_users() -> list[dict]:
    result = _hub_api("/api/hub/apps/users", {}, method="GET")
    return result.get("items", []) if result.get("ok") and isinstance(result.get("items"), list) else []


def _hub_list_admin_users() -> list[dict]:
    return [
        item
        for item in _hub_list_users()
        if isinstance(item, dict) and str(item.get("role") or "user").strip().lower() == "admin"
    ]


def _hub_create_user(payload: dict) -> dict:
    return _hub_api("/api/hub/apps/users", payload, method="POST")


def _hub_update_user_role(user_id: int, role: str) -> dict:
    return _hub_api(f"/api/hub/apps/users/{int(user_id)}", {"role": role}, method="PATCH")


def _hub_delete_user_access(user_id: int) -> dict:
    return _hub_api(f"/api/hub/apps/users/{int(user_id)}", {}, method="DELETE")


def _hub_user_id_for_local_user(user_id: int) -> int:
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT username FROM users WHERE id=?",
            (int(user_id),),
        ).fetchone()
    username = str(row["username"] or "").strip() if row is not None else ""
    if username:
        for item in _hub_list_users():
            if not isinstance(item, dict):
                continue
            if str(item.get("username") or "").strip().lower() == username.lower():
                try:
                    return int(item.get("id") or user_id)
                except Exception:
                    break
    return int(user_id)


def _managed_home_folder(conn, username: str, first_name: str = "", last_initial: str = "", user_id: Optional[int] = None) -> str:
    base_segment = user_profile_folder_segment(username, first_name, last_initial, user_id=user_id)
    home_folder = normalize_folder_path(f"users/{base_segment}")
    suffix = 1
    while _home_folder_is_in_use(conn, home_folder):
        row = conn.execute("SELECT id FROM users WHERE home_folder=?", (home_folder,)).fetchone()
        if row is not None and user_id is not None and int(row["id"]) == int(user_id):
            break
        suffix += 1
        home_folder = normalize_folder_path(f"users/{base_segment}-{suffix}")
    return home_folder


def _ensure_managed_local_user(
    hub_user: dict,
    first_name: str = "",
    last_name: str = "",
    language: str = "",
) -> User:
    hub_user_id = int(hub_user["id"])
    username = normalize_username(str(hub_user.get("username") or ""))
    app_role = str(hub_user.get("role") or "user").strip().lower()
    hub_role = str(hub_user.get("hub_role") or app_role).strip().lower()
    role = "admin" if app_role == "admin" or hub_role == "admin" else "user"
    raw_first_name = first_name or str(hub_user.get("first_name") or "").strip()
    raw_last_name = last_name or str(hub_user.get("last_name") or hub_user.get("last_initial") or "").strip()
    raw_language = language or str(hub_user.get("language") or DEFAULT_USER_LANGUAGE).strip()
    clean_first_name = normalize_person_name(raw_first_name or username, "Navn", required=False, forbid_email=False)
    clean_last_initial = last_name_to_initial(raw_last_name, required=False, forbid_email=False)
    lang = normalize_user_language(raw_language)
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT id, username, home_folder, password_hash FROM users WHERE lower(username)=lower(?) LIMIT 1",
            (username,),
        ).fetchone()
        if row is None:
            id_row = conn.execute(
                "SELECT id, username, home_folder, password_hash FROM users WHERE id=?",
                (hub_user_id,),
            ).fetchone()
            if id_row is not None:
                id_username = str(id_row["username"] or "").strip()
                id_is_managed = str(id_row["password_hash"] or "") == "fjordhub-managed"
                if id_is_managed or id_username.lower() == username.lower():
                    row = id_row
        if row is None:
            id_available = conn.execute("SELECT 1 FROM users WHERE id=? LIMIT 1", (hub_user_id,)).fetchone() is None
            insert_user_id = hub_user_id if id_available else None
            home_folder = _managed_home_folder(conn, username, clean_first_name, clean_last_initial, insert_user_id)
            if insert_user_id is not None:
                conn.execute(
                    """
                    INSERT INTO users(id, username, first_name, last_initial, language, password_hash, role, home_folder, created_at, updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        insert_user_id,
                        username,
                        clean_first_name,
                        clean_last_initial,
                        lang,
                        "fjordhub-managed",
                        role,
                        home_folder,
                        now_iso(),
                        now_iso(),
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO users(username, first_name, last_initial, language, password_hash, role, home_folder, created_at, updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        username,
                        clean_first_name,
                        clean_last_initial,
                        lang,
                        "fjordhub-managed",
                        role,
                        home_folder,
                        now_iso(),
                        now_iso(),
                    ),
                )
        else:
            user_id = int(row["id"])
            conn.execute(
                """
                UPDATE users
                SET username=?, first_name=?, last_initial=?, language=?, password_hash=?, role=?, updated_at=?
                WHERE id=?
                """,
                (username, clean_first_name, clean_last_initial, lang, "fjordhub-managed", role, now_iso(), user_id),
            )
        conn.commit()
    with closing(get_conn()) as conn:
        synced = conn.execute(
            "SELECT id FROM users WHERE lower(username)=lower(?) LIMIT 1",
            (username,),
        ).fetchone()
    user = get_user_by_id(int(synced["id"])) if synced is not None else None
    if user is None:
        raise RuntimeError("Kunne ikke oprette lokal FjordHub-profil.")
    ensure_user_home_folder(user.id, user.username, user.home_folder)
    return user


def _serialize_managed_user(hub_user: dict) -> dict:
    user = _ensure_managed_local_user(hub_user)
    with closing(get_conn()) as conn:
        row = conn.execute(
            """
            SELECT id, username, first_name, last_initial, language, role, home_folder, created_at,
                   app_onboarding_seen_v1, app_onboarding_enabled
            FROM users
            WHERE id=?
            """,
            (int(user.id),),
        ).fetchone()
    return serialize_admin_user_row(row) if row is not None else {
        "id": int(user.id),
        "username": user.username,
        "role": user.role,
        "home_folder": user.home_folder,
    }


def _api_admin_users_managed():
    if request.method == "GET":
        for item in _hub_list_users():
            try:
                _ensure_managed_local_user(item)
            except Exception:
                pass
        with closing(get_conn()) as conn:
            rows = conn.execute(
                """
                SELECT id, username, first_name, last_initial, language, role, home_folder, created_at,
                       app_onboarding_seen_v1, app_onboarding_enabled
                FROM users
                ORDER BY id
                """
            ).fetchall()
        return jsonify({
            "ok": True,
            "items": [serialize_admin_user_row(row) for row in rows],
        })

    body = request.get_json(silent=True) or {}
    first_name = str(body.get("first_name") or "").strip()
    last_name = str(body.get("last_name") or "").strip()
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    password2 = str(body.get("password2") or "")
    role = str(body.get("role") or "user").strip().lower()
    language = normalize_user_language(body.get("language"))
    if password != password2:
        return jsonify({"ok": False, "error": "Adgangskoderne matcher ikke"}), 400
    if role not in {"admin", "user"}:
        role = "user"
    result = _hub_create_user({
        "username": username,
        "password": password,
        "role": role,
        "first_name": first_name,
        "last_name": last_name,
        "language": language,
    })
    if not result.get("ok"):
        return jsonify({"ok": False, "error": result.get("error") or "Kunne ikke oprette bruger i FjordHub"}), 400
    hub_user = result.get("user") or result.get("item") or {}
    if isinstance(hub_user, dict):
        _ensure_managed_local_user(hub_user, first_name=first_name, last_name=last_name, language=language)
        item = _serialize_managed_user(hub_user)
    else:
        item = None
    return jsonify({"ok": True, "item": item})


def _hub_sync_user(
    username: str,
    role: str,
    password: str = "",
    first_name: str = "",
    last_name: str = "",
    language: str = "",
) -> None:
    if not _fjordhub_managed():
        return
    payload: dict[str, str] = {
        "username": username,
        "role": "admin" if str(role or "").strip().lower() == "admin" else "user",
    }
    if password:
        payload["password"] = password
    if first_name:
        payload["first_name"] = first_name
    if last_name:
        payload["last_name"] = last_name
    if language:
        payload["language"] = language
    _hub_create_user(payload)


@app.route("/api/hub/users", methods=["GET", "POST"])
def hub_users():
    if not _hub_authorized():
        return jsonify({"ok": False, "error": "Uautoriseret"}), 401
    if _fjordhub_managed():
        return jsonify({"ok": False, "error": "Lokal bruger-provisionering er slået fra i FjordHub-managed mode."}), 410
    if request.method == "GET":
        with closing(get_conn()) as conn:
            rows = conn.execute(
                "SELECT id, username, first_name, last_initial, role, created_at FROM users ORDER BY id"
            ).fetchall()
        return jsonify({"ok": True, "items": [
            {"id": r["id"], "username": r["username"],
             "name": f"{r['first_name']} {r['last_initial']}".strip(),
             "role": r["role"] or "user", "created_at": r["created_at"]}
            for r in rows
        ]})
    data = request.get_json(silent=True) or {}
    username = str(data.get("username") or "").strip()
    password = str(data.get("password") or "")
    role = str(data.get("role") or "user").strip().lower()
    name = str(data.get("name") or username).strip()
    first_name = name.split()[0] if name else username
    if role not in ("admin", "user"):
        role = "user"
    if not username or not password:
        return jsonify({"ok": False, "error": "username og password påkrævet"}), 400
    if len(password) < 4:
        return jsonify({"ok": False, "error": "Adgangskode skal være mindst 4 tegn"}), 400
    try:
        create_user(username, password, role, first_name=first_name, require_name=False)
        return jsonify({"ok": True}), 201
    except sqlite3.IntegrityError:
        return jsonify({"ok": False, "error": "Brugernavn findes allerede"}), 409
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/hub/users/<int:user_id>", methods=["PATCH", "DELETE"])
def hub_user(user_id: int):
    if not _hub_authorized():
        return jsonify({"ok": False, "error": "Uautoriseret"}), 401
    if _fjordhub_managed():
        return jsonify({"ok": False, "error": "Lokal bruger-provisionering er slået fra i FjordHub-managed mode."}), 410
    if request.method == "DELETE":
        with closing(get_conn()) as conn:
            conn.execute("DELETE FROM users WHERE id=?", (user_id,))
            conn.commit()
        return jsonify({"ok": True})
    data = request.get_json(silent=True) or {}
    role = str(data.get("role") or "user").strip().lower()
    if role not in ("admin", "user"):
        return jsonify({"ok": False, "error": "Ugyldig rolle"}), 400
    with closing(get_conn()) as conn:
        conn.execute("UPDATE users SET role=? WHERE id=?", (role, user_id))
        conn.commit()
    return jsonify({"ok": True})


@app.route("/api/admin/users/<int:user_id>", methods=["PATCH"])
@login_required
def api_admin_users_update(user_id: int):
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    body = request.get_json(silent=True) or {}
    if _fjordhub_managed():
        with closing(get_conn()) as conn:
            row = conn.execute(
                "SELECT id, username, password_hash, role FROM users WHERE id=?",
                (int(user_id),),
            ).fetchone()
        if row is not None and str(row["password_hash"] or "") == "fjordhub-managed":
            role = "admin" if str(body.get("role") or "admin").strip().lower() == "admin" else "user"
            if int(user_id) == int(current_user.id) and role != "admin":
                return jsonify({"ok": False, "error": "Du kan ikke fjerne admin-rollen fra dig selv"}), 400
            try:
                first_name = normalize_person_name(str(body.get("first_name") or ""), "Navn", required=True, forbid_email=True)
                last_initial = last_name_to_initial(str(body.get("last_name") or body.get("last_initial") or ""), required=True, forbid_email=True)
                language = normalize_user_language(body.get("language"))
            except ValueError as exc:
                return jsonify({"ok": False, "error": str(exc)}), 400
            existing_username = str(row["username"] or "").strip()
            requested_username = normalize_username(str(body.get("username") or existing_username))
            if requested_username.lower() != existing_username.lower():
                return jsonify({"ok": False, "error": "Brugernavn styres i FjordHub"}), 400
            hub_result = _hub_update_user_role(_hub_user_id_for_local_user(user_id), role)
            if not hub_result.get("ok"):
                return jsonify({"ok": False, "error": hub_result.get("error") or "Kunne ikke opdatere rolle i FjordHub"}), 400
            with closing(get_conn()) as conn:
                conn.execute(
                    "UPDATE users SET first_name=?, last_initial=?, language=?, role=?, updated_at=? WHERE id=?",
                    (first_name, last_initial, language, role, now_iso(), int(user_id)),
                )
                conn.commit()
            with closing(get_conn()) as conn:
                updated = conn.execute(
                    """
                    SELECT id, username, first_name, last_initial, language, role, home_folder, created_at,
                           app_onboarding_seen_v1, app_onboarding_enabled
                    FROM users
                    WHERE id=?
                    """,
                    (int(user_id),),
                ).fetchone()
            return jsonify({"ok": True, "item": serialize_admin_user_row(updated) if updated is not None else None})
        if str(body.get("role") or "user").strip().lower() in {"admin", "user"}:
            return jsonify({"ok": False, "error": "Brugere i managed mode oprettes og styres i FjordHub"}), 400

    try:
        first_name = normalize_person_name(str(body.get("first_name") or ""), "Navn", required=True, forbid_email=True)
        last_initial = last_name_to_initial(str(body.get("last_name") or body.get("last_initial") or ""), required=True, forbid_email=True)
        username = normalize_username(str(body.get("username") or ""))
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    role = "admin" if str(body.get("role") or "user").strip().lower() == "admin" else "user"
    language = normalize_user_language(body.get("language"))
    if int(user_id) == int(current_user.id) and role != "admin":
        return jsonify({"ok": False, "error": "Du kan ikke fjerne admin-rollen fra dig selv"}), 400

    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT id, username FROM users WHERE id=?",
            (int(user_id),),
        ).fetchone()
        if row is None:
            return jsonify({"ok": False, "error": "Bruger findes ikke"}), 404

        existing = conn.execute(
            "SELECT id FROM users WHERE lower(username)=lower(?) AND id<>? LIMIT 1",
            (username, int(user_id)),
        ).fetchone()
        if existing is not None:
            return jsonify({"ok": False, "error": "Brugernavn findes allerede"}), 409

        old_username = str(row["username"] or "").strip()
        username_changed = old_username.lower() != username.lower()
        conn.execute(
            "UPDATE users SET username=?, first_name=?, last_initial=?, language=?, role=? WHERE id=?",
            (username, first_name, last_initial, language, role, int(user_id)),
        )

        if username_changed and old_username:
            username_match = (old_username,)
            conn.execute(
                """
                UPDATE tracking_shipments
                SET target_username=?
                WHERE lower(trim(COALESCE(target_username, ''))) = lower(trim(?))
                """,
                (username, *username_match),
            )
            conn.execute(
                """
                UPDATE files
                SET uploaded_by=?
                WHERE lower(trim(COALESCE(uploaded_by, ''))) = lower(trim(?))
                """,
                (username, *username_match),
            )
            conn.execute(
                """
                UPDATE files
                SET printed_by=?
                WHERE lower(trim(COALESCE(printed_by, ''))) = lower(trim(?))
                """,
                (username, *username_match),
            )
            conn.execute(
                """
                UPDATE file_attachments
                SET uploaded_by=?
                WHERE lower(trim(COALESCE(uploaded_by, ''))) = lower(trim(?))
                """,
                (username, *username_match),
            )
            conn.execute(
                "UPDATE print_ready_projects SET owner_username=? WHERE owner_user_id=?",
                (username, int(user_id)),
            )
            conn.execute(
                """
                UPDATE print_ready_projects
                SET created_by=?
                WHERE lower(trim(COALESCE(created_by, ''))) = lower(trim(?))
                """,
                (username, *username_match),
            )
            conn.execute(
                """
                UPDATE zip_jobs
                SET created_by=?
                WHERE lower(trim(COALESCE(created_by, ''))) = lower(trim(?))
                """,
                (username, *username_match),
            )

        updated = conn.execute(
            """
            SELECT id, username, first_name, last_initial, language, role, home_folder, created_at,
                   app_onboarding_seen_v1, app_onboarding_enabled
            FROM users
            WHERE id=?
            """,
            (int(user_id),),
        ).fetchone()
        conn.commit()

    log_activity(
        kind="admin",
        action="user-update",
        message=f"Bruger opdateret: {username}",
        level="info",
        actor=str(current_user.username or ""),
        target=username,
    )
    return jsonify({"ok": True, "item": serialize_admin_user_row(updated) if updated is not None else None})


@app.route("/api/admin/users/<int:user_id>/force-guide", methods=["POST"])
@login_required
def api_admin_users_force_guide(user_id: int):
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    with closing(get_conn()) as conn:
        row = conn.execute(
            """
            SELECT id, username, first_name, last_initial, language, role, home_folder, created_at,
                   app_onboarding_seen_v1, app_onboarding_enabled
            FROM users
            WHERE id=?
            """,
            (int(user_id),),
        ).fetchone()
        if row is None:
            return jsonify({"ok": False, "error": "Bruger findes ikke"}), 404

        conn.execute(
            """
            UPDATE users
            SET app_onboarding_seen_v1=0,
                app_onboarding_enabled=1
            WHERE id=?
            """,
            (int(user_id),),
        )
        updated = conn.execute(
            """
            SELECT id, username, first_name, last_initial, language, role, home_folder, created_at,
                   app_onboarding_seen_v1, app_onboarding_enabled
            FROM users
            WHERE id=?
            """,
            (int(user_id),),
        ).fetchone()
        conn.commit()

    username = str(row["username"] or "")
    log_activity(
        kind="admin",
        action="user-force-guide",
        message=f"Guide nulstillet for bruger: {username}",
        level="info",
        actor=str(current_user.username or ""),
        target=username,
    )
    return jsonify({"ok": True, "item": serialize_admin_user_row(updated) if updated is not None else None})


@app.route("/api/admin/users/<int:user_id>", methods=["DELETE"])
@login_required
def api_admin_users_delete(user_id: int):
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403
    if _fjordhub_managed():
        with closing(get_conn()) as conn:
            row = conn.execute(
                "SELECT id, password_hash FROM users WHERE id=?",
                (int(user_id),),
            ).fetchone()
        if row is not None and str(row["password_hash"] or "") == "fjordhub-managed":
            if int(user_id) == int(current_user.id):
                return jsonify({"ok": False, "error": "Du kan ikke slette dig selv"}), 400
            result = _hub_delete_user_access(_hub_user_id_for_local_user(user_id))
            if not result.get("ok"):
                return jsonify({"ok": False, "error": result.get("error") or "Kunne ikke fjerne adgang i FjordHub"}), 400
            return jsonify({"ok": True})
    if int(user_id) == int(current_user.id):
        return jsonify({"ok": False, "error": "Du kan ikke slette dig selv"}), 400

    with closing(get_conn()) as conn:
        row = conn.execute("SELECT id, username FROM users WHERE id=?", (int(user_id),)).fetchone()
        if row is None:
            return jsonify({"ok": False, "error": "Bruger findes ikke"}), 404

        deleted_tracking = 0
        username = str(row["username"] or "").strip()
        if username:
            count_row = conn.execute(
                """
                SELECT COUNT(*) AS c
                FROM tracking_shipments
                WHERE lower(trim(COALESCE(target_username, ''))) = lower(trim(?))
                """,
                (username,),
            ).fetchone()
            deleted_tracking = int(count_row["c"] or 0) if count_row else 0
            conn.execute(
                """
                DELETE FROM tracking_shipments
                WHERE lower(trim(COALESCE(target_username, ''))) = lower(trim(?))
                """,
                (username,),
            )

        conn.execute("DELETE FROM user_folder_access WHERE user_id=?", (int(user_id),))
        conn.execute("DELETE FROM users WHERE id=?", (int(user_id),))
        conn.commit()

    return jsonify({"ok": True, "deleted_tracking": deleted_tracking})


@app.route("/api/admin/logs", methods=["GET", "DELETE"])
@login_required
def api_admin_logs():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    if request.method == "DELETE":
        with closing(get_conn()) as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM activity_logs").fetchone()
            deleted = int(row["c"] or 0) if row else 0
            conn.execute("DELETE FROM activity_logs")
            conn.commit()
        return jsonify({"ok": True, "deleted": deleted})

    try:
        limit = int(str(request.args.get("limit") or str(ACTIVITY_LOG_LIMIT_DEFAULT)))
    except Exception:
        limit = ACTIVITY_LOG_LIMIT_DEFAULT
    limit = max(20, min(limit, ACTIVITY_LOG_LIMIT_MAX))

    with closing(get_conn()) as conn:
        rows = conn.execute(
            """
            SELECT id, level, kind, action, target, folder_path, message, actor, file_id, job_id, created_at
            FROM activity_logs
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

    items: list[dict] = []
    for row in rows:
        level = str(row["level"] or "info").strip().lower() or "info"
        kind = str(row["kind"] or "system").strip().lower() or "system"
        action = str(row["action"] or "event").strip().lower() or "event"
        items.append(
            {
                "id": int(row["id"]),
                "level": level,
                "level_label": level.upper(),
                "kind": kind,
                "kind_label": ACTIVITY_KIND_LABELS.get(kind, kind.capitalize()),
                "action": action,
                "action_label": action.replace("-", " "),
                "timestamp": str(row["created_at"] or ""),
                "folder_path": str(row["folder_path"] or ""),
                "target": str(row["target"] or ""),
                "message": str(row["message"] or ""),
                "actor": str(row["actor"] or ""),
                "file_id": int(row["file_id"] or 0),
                "job_id": int(row["job_id"] or 0),
            }
        )

    return jsonify({"ok": True, "items": items, "count": len(items)})


def serialize_rejected_file_type_row(row: sqlite3.Row) -> dict:
    return {
        "id": int(row["id"]),
        "ext": str(row["ext"] or "(ingen)"),
        "filename": str(row["filename"] or ""),
        "context": str(row["context"] or ""),
        "reason": str(row["reason"] or ""),
        "folder_path": str(row["folder_path"] or ""),
        "actor": str(row["actor"] or ""),
        "source": str(row["source"] or "server"),
        "created_at": str(row["created_at"] or ""),
        "created_at_display": format_local_datetime(row["created_at"]),
    }


@app.route("/api/rejected-file-types", methods=["POST"])
@login_required
def api_rejected_file_types_record():
    body = request.get_json(silent=True) or {}
    raw_items = body.get("items")
    if not isinstance(raw_items, list):
        raw_items = [body]

    recorded = 0
    for item in raw_items[:50]:
        if not isinstance(item, dict):
            continue
        filename = str(item.get("filename") or item.get("name") or "").strip()
        if not filename:
            continue
        reason = str(item.get("reason") or "Filtypen er ikke tilladt").strip()
        context = str(item.get("context") or "upload").strip()
        folder_path = str(item.get("folder_path") or item.get("folder") or "").strip()
        log_rejected_file_type(
            filename,
            reason,
            context=context,
            actor=str(current_user.username or ""),
            folder_path=folder_path,
            source="client",
        )
        recorded += 1

    return jsonify({"ok": True, "recorded": recorded})


@app.route("/api/admin/rejected-file-types", methods=["GET", "DELETE"])
@login_required
def api_admin_rejected_file_types():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Kun admin"}), 403

    if request.method == "DELETE":
        with closing(get_conn()) as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM rejected_file_types").fetchone()
            deleted = int(row["c"] or 0) if row else 0
            conn.execute("DELETE FROM rejected_file_types")
            conn.commit()
        return jsonify({"ok": True, "deleted": deleted})

    with closing(get_conn()) as conn:
        summary_rows = conn.execute(
            """
            SELECT ext, COUNT(*) AS count, MAX(id) AS latest_id
            FROM rejected_file_types
            GROUP BY ext
            ORDER BY latest_id DESC
            """
        ).fetchall()
        latest_ids = [int(row["latest_id"] or 0) for row in summary_rows if int(row["latest_id"] or 0) > 0]
        latest_by_id: dict[int, sqlite3.Row] = {}
        if latest_ids:
            placeholders = ",".join("?" for _ in latest_ids)
            latest_rows = conn.execute(
                f"""
                SELECT id, ext, filename, context, reason, folder_path, actor, source, created_at
                FROM rejected_file_types
                WHERE id IN ({placeholders})
                """,
                tuple(latest_ids),
            ).fetchall()
            latest_by_id = {int(row["id"]): row for row in latest_rows}

        recent_rows = conn.execute(
            """
            SELECT id, ext, filename, context, reason, folder_path, actor, source, created_at
            FROM rejected_file_types
            ORDER BY id DESC
            LIMIT 200
            """
        ).fetchall()

    items: list[dict] = []
    for summary_row in summary_rows:
        latest_id = int(summary_row["latest_id"] or 0)
        latest = latest_by_id.get(latest_id)
        if latest is None:
            continue
        item = serialize_rejected_file_type_row(latest)
        item["count"] = int(summary_row["count"] or 0)
        items.append(item)

    recent = [serialize_rejected_file_type_row(row) for row in recent_rows]
    return jsonify({"ok": True, "items": items, "recent": recent, "count": len(items)})


@app.route("/api/shares", methods=["GET", "POST"])
@login_required
def api_shares():
    if request.method == "GET":
        with closing(get_conn()) as conn:
            if current_user.is_admin:
                rows = conn.execute(
                    """
                    SELECT s.*, u.username AS created_by_username
                    FROM share_links s
                    LEFT JOIN users u ON u.id = s.created_by_user_id
                    WHERE COALESCE(s.project_id, 0)=0
                    ORDER BY s.id DESC
                    """
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT s.*, u.username AS created_by_username
                    FROM share_links s
                    LEFT JOIN users u ON u.id = s.created_by_user_id
                    WHERE s.created_by_user_id=? AND COALESCE(s.project_id, 0)=0
                    ORDER BY s.id DESC
                    """,
                    (int(current_user.id),),
                ).fetchall()

            items: list[dict] = []
            for row in rows:
                share_id = int(row["id"])
                folder_paths = get_share_folders(conn, share_id, str(row["folder_path"] or ""))
                token_plain = str(row["token_plain"] or "")
                link = build_share_url(token_plain, bool(int(row["use_external_base_url"] or 0))) if token_plain else ""
                items.append(
                    {
                        "id": share_id,
                        "share_name": str(row["share_name"] or ""),
                        "permission": str(row["permission"] or "view"),
                        "folder_path": str(row["folder_path"] or ""),
                        "folder_paths": folder_paths,
                        "expires_at": str(row["expires_at"] or ""),
                        "revoked": bool(int(row["revoked"] or 0)),
                        "use_external_base_url": bool(int(row["use_external_base_url"] or 0)),
                        "require_visitor_name": bool(int(row["require_visitor_name"] or 0)),
                        "password_enabled": bool(str(row["password_hash"] or "").strip()),
                        "created_by_user_id": int(row["created_by_user_id"] or 0),
                        "created_by_username": str(row["created_by_username"] or ""),
                        "created_at": str(row["created_at"] or ""),
                        "last_used_at": str(row["last_used_at"] or ""),
                        "link": link,
                    }
                )

        return jsonify({"ok": True, "items": items})

    body = request.get_json(silent=True) or {}
    raw_folders = body.get("folder_paths")
    folder_paths_raw: list[str]
    if isinstance(raw_folders, list):
        folder_paths_raw = [str(v or "") for v in raw_folders]
    else:
        folder_paths_raw = [str(body.get("folder_path") or "")]

    folder_paths: list[str] = []
    for raw in folder_paths_raw:
        try:
            folder = normalize_folder_path(raw)
        except ValueError:
            continue
        if not folder:
            continue
        if folder not in folder_paths:
            folder_paths.append(folder)

    if not folder_paths:
        return jsonify({"ok": False, "error": "Vælg mindst en mappe"}), 400

    for folder in folder_paths:
        if not permission_allows(permission_for_user_folder(current_user, folder), "manage"):
            return jsonify({"ok": False, "error": f"Ingen delingsrettighed til mappe: {folder}"}), 403
        _, abs_folder = folder_abs_path(folder)
        if not abs_folder.exists() or not abs_folder.is_dir():
            return jsonify({"ok": False, "error": f"Mappe findes ikke: {folder}"}), 404

    permission = str(body.get("permission") or "view").strip().lower()
    if permission not in {"view", "upload", "manage"}:
        permission = "view"

    share_name = str(body.get("share_name") or "").strip()
    if not share_name:
        share_name = folder_paths[0] if len(folder_paths) == 1 else f"{len(folder_paths)} mapper"
    if len(share_name) > 120:
        share_name = share_name[:120]

    expires_at = expiry_from_payload(body)
    use_external_base_url = 1 if parse_bool(body.get("use_external_base_url")) else 0

    password_raw = str(body.get("password") or "")
    password_hash = ""
    if password_raw:
        if len(password_raw) < 4:
            return jsonify({"ok": False, "error": "Password skal være mindst 4 tegn"}), 400
        password_hash = generate_password_hash(password_raw)

    require_visitor_name = 1 if parse_bool(body.get("require_visitor_name")) else 0

    token_plain = secrets.token_urlsafe(18)
    token_hash = token_digest(token_plain)

    with closing(get_conn()) as conn:
        cur = conn.execute(
            """
            INSERT INTO share_links(
                token_hash, token_plain, share_name, folder_path,
                permission, expires_at, revoked, use_external_base_url,
                password_hash, require_visitor_name, created_by_user_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)
            """,
            (
                token_hash,
                token_plain,
                share_name,
                folder_paths[0],
                permission,
                expires_at,
                int(use_external_base_url),
                password_hash or None,
                int(require_visitor_name),
                int(current_user.id),
                now_iso(),
            ),
        )
        share_id = int(cur.lastrowid)
        for folder in folder_paths:
            conn.execute(
                "INSERT OR IGNORE INTO share_link_folders(share_id, folder_path, created_at) VALUES(?,?,?)",
                (share_id, folder, now_iso()),
            )
        conn.commit()

    link = build_share_url(token_plain, bool(use_external_base_url))

    return jsonify(
        {
            "ok": True,
            "id": share_id,
            "share_name": share_name,
            "permission": permission,
            "folder_paths": folder_paths,
            "expires_at": expires_at,
            "link": link,
            "token": token_plain,
        }
    )


@app.route("/api/shares/<int:share_id>/revoke", methods=["POST"])
@login_required
def api_share_revoke(share_id: int):
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT id, created_by_user_id FROM share_links WHERE id=?",
            (int(share_id),),
        ).fetchone()
        if row is None:
            return jsonify({"ok": False, "error": "Share findes ikke"}), 404
        if not current_user.is_admin and int(row["created_by_user_id"] or 0) != int(current_user.id):
            return jsonify({"ok": False, "error": "Ingen adgang"}), 403

        conn.execute("UPDATE share_links SET revoked=1 WHERE id=?", (int(share_id),))
        conn.commit()

    return jsonify({"ok": True})


@app.route("/api/shares/<int:share_id>", methods=["DELETE"])
@login_required
def api_share_delete(share_id: int):
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT id, created_by_user_id FROM share_links WHERE id=?",
            (int(share_id),),
        ).fetchone()
        if row is None:
            return jsonify({"ok": False, "error": "Share findes ikke"}), 404
        if not current_user.is_admin and int(row["created_by_user_id"] or 0) != int(current_user.id):
            return jsonify({"ok": False, "error": "Ingen adgang"}), 403

        conn.execute("DELETE FROM share_link_folders WHERE share_id=?", (int(share_id),))
        conn.execute("DELETE FROM share_links WHERE id=?", (int(share_id),))
        conn.commit()

    return jsonify({"ok": True})


@app.route("/s/<token>", methods=["GET"])
def shared_page(token: str):
    return render_template("shared_folder.html", token=token)


@app.route("/api/share/<token>/auth", methods=["POST"])
def api_share_auth(token: str):
    row = resolve_share(token)
    if row is None:
        return jsonify({"ok": False, "error": "Share-link er ugyldigt"}), 404

    if int(row["revoked"] or 0) or share_is_expired(row["expires_at"]):
        return jsonify({"ok": False, "error": "Share-link er ikke aktivt"}), 403

    body = request.get_json(silent=True) or {}
    password = str(body.get("password") or "")
    visitor_name = str(body.get("visitor_name") or "").strip()
    require_visitor_name = bool(int(row["require_visitor_name"] or 0))

    stored_hash = str(row["password_hash"] or "")
    if stored_hash:
        if not password or not check_password_hash(stored_hash, password):
            return jsonify({"ok": False, "error": "Forkert password"}), 401

    if require_visitor_name and len(visitor_name) < 2:
        return jsonify({"ok": False, "error": "Besøgernavn er påkrævet"}), 400

    share_id = int(row["id"])
    session[share_session_key(share_id)] = True
    if visitor_name:
        session[share_visitor_key(share_id)] = visitor_name

    return jsonify({"ok": True})


@app.route("/api/share/<token>/info", methods=["GET"])
def api_share_info(token: str):
    row, err, folders = share_access(token, required="view")
    if err is not None:
        status = 401 if err.get("requires_auth") else 403
        return jsonify(err), status

    share_id = int(row["id"])
    permission = str(row["permission"] or "view")
    touch_share_used(share_id)

    return jsonify(
        {
            "ok": True,
            "share": {
                "id": share_id,
                "share_name": str(row["share_name"] or ""),
                "permission": permission,
                "can_upload": permission_allows(permission, "upload"),
                "can_delete": permission_allows(permission, "manage"),
                "folder_paths": folders,
                "require_visitor_name": bool(int(row["require_visitor_name"] or 0)),
                "expires_at": str(row["expires_at"] or ""),
            },
        }
    )


@app.post("/api/share/<token>/thumbnails")
@app.route("/api/share/<token>/files", methods=["GET"])
def api_share_files(token: str):
    row, err, folders = share_access(token, required="view")
    if err is not None:
        status = 401 if err.get("requires_auth") else 403
        return jsonify(err), status

    if not folders:
        return jsonify({"ok": True, "items": []})

    where_sql, params = _folder_clauses(folders)
    thumbnails_only = request.method == "POST"
    if thumbnails_only:
        ids = _status_file_ids(request.get_json(silent=True))
        if not ids:
            return jsonify(ok=False, error="Vælg mellem 1 og 200 filer"), 400
        placeholders = ",".join("?" for _ in ids)
        query = ("SELECT id, folder_path, printed, thumb_rel, thumb_updated_at, thumb_status "
                 f"FROM files WHERE ({where_sql}) AND id IN ({placeholders})")
        params = [*params, *ids]
    else:
        query = f"SELECT * FROM files WHERE {where_sql} ORDER BY uploaded_at DESC, id DESC"
    with closing(get_conn()) as conn:
        rows = conn.execute(query, params).fetchall()

    rows = [r for r in rows if share_folder_allowed(r["folder_path"], folders)
            and not _is_print_ready_project_files_folder_path(str(r["folder_path"] or ""))]

    allowed_ids = _share_row_file_ids(row)
    if allowed_ids:
        allowed_set = set(int(v) for v in allowed_ids)
        rows = [r for r in rows if int(r["id"] or 0) in allowed_set]
    if _share_row_printed_only(row):
        rows = [r for r in rows if bool(int(r["printed"] or 0))]

    if thumbnails_only:
        return jsonify(ok=True, items=[
            dict(id=r["id"], thumb_status=r["thumb_status"] or "none",
                 thumb_url=_thumb_url_for_row(r, "api_share_file_thumb", token=token, file_id=r["id"])
                 if r["thumb_rel"] else "") for r in rows
        ])

    touch_share_used(int(row["id"]))

    paired_rows = _pair_visible_file_rows_with_slice_output(rows)
    items = [serialize_file_row(r, share_token=token, slice_output_row=slice_output_row) for r, slice_output_row in paired_rows]
    return jsonify({"ok": True, "items": items})


def _share_file_row(token: str, file_id: int, needed: str) -> Tuple[Optional[sqlite3.Row], Optional[dict], Optional[sqlite3.Row], list[str]]:
    share_row, err, folders = share_access(token, required=needed)
    if err is not None:
        return None, err, None, folders

    with closing(get_conn()) as conn:
        file_row = conn.execute(
            "SELECT * FROM files WHERE id=?",
            (int(file_id),),
        ).fetchone()

    if file_row is None:
        return None, {"ok": False, "error": "Filen findes ikke"}, share_row, folders

    file_folder = normalize_folder_path(str(file_row["folder_path"] or ""))
    if _is_print_ready_project_files_folder_path(file_folder):
        return None, {"ok": False, "error": "Filen findes ikke"}, share_row, folders
    if not share_folder_allowed(file_folder, folders):
        return None, {"ok": False, "error": "Filen tilhører ikke denne deling"}, share_row, folders
    if not _share_row_allows_file_id(share_row, int(file_id)):
        return None, {"ok": False, "error": "Filen er ikke med i denne deling"}, share_row, folders
    if _share_row_printed_only(share_row) and not bool(int(file_row["printed"] or 0)):
        return None, {"ok": False, "error": "Filen er ikke markeret som printet"}, share_row, folders

    return file_row, None, share_row, folders


@app.route("/api/share/<token>/file/<int:file_id>/content", methods=["GET"])
def api_share_file_content(token: str, file_id: int):
    file_row, err, share_row, _ = _share_file_row(token, file_id, "view")
    if err is not None:
        status = 401 if err.get("requires_auth") else 403
        return jsonify(err), status
    external_url = _external_link_url_from_row(file_row)
    if external_url:
        touch_share_used(int(share_row["id"]))
        return redirect(external_url)

    try:
        path = file_disk_path(file_row)
    except Exception:
        return jsonify({"ok": False, "error": "Ugyldig filsti"}), 400

    if not path.exists() or not path.is_file():
        return jsonify({"ok": False, "error": "Filen findes ikke på disk"}), 404

    touch_share_used(int(share_row["id"]))
    mimetype = guess_mime(str(file_row["filename"] or ""), str(file_row["ext"] or ""))
    return send_file(path, mimetype=mimetype, as_attachment=False)


@app.route("/api/share/<token>/file/<int:file_id>/download", methods=["GET"])
def api_share_file_download(token: str, file_id: int):
    file_row, err, share_row, _ = _share_file_row(token, file_id, "view")
    if err is not None:
        status = 401 if err.get("requires_auth") else 403
        return jsonify(err), status
    external_url = _external_link_url_from_row(file_row)
    if external_url:
        touch_share_used(int(share_row["id"]))
        return redirect(external_url)

    try:
        path = file_disk_path(file_row)
    except Exception:
        return jsonify({"ok": False, "error": "Ugyldig filsti"}), 400

    if not path.exists() or not path.is_file():
        return jsonify({"ok": False, "error": "Filen findes ikke på disk"}), 404

    touch_share_used(int(share_row["id"]))
    return send_file(path, as_attachment=True, download_name=str(file_row["filename"] or path.name))


@app.route("/api/share/<token>/file/<int:file_id>/thumb", methods=["GET"])
def api_share_file_thumb(token: str, file_id: int):
    file_row, err, share_row, _ = _share_file_row(token, file_id, "view")
    if err is not None:
        status = 401 if err.get("requires_auth") else 403
        return jsonify(err), status

    thumb_path = file_thumb_path(file_row)
    if thumb_path is None or not thumb_path.exists() or not thumb_path.is_file():
        return jsonify({"ok": False, "error": "Thumbnail ikke klar endnu"}), 404

    touch_share_used(int(share_row["id"]))
    return _send_thumb_response_cached(thumb_path)


@app.route("/api/share/<token>/file/<int:file_id>", methods=["DELETE"])
def api_share_file_delete(token: str, file_id: int):
    file_row, err, share_row, _ = _share_file_row(token, file_id, "manage")
    if err is not None:
        status = 401 if err.get("requires_auth") else 403
        return jsonify(err), status

    try:
        path = file_disk_path(file_row)
        if path.exists() and path.is_file():
            path.unlink(missing_ok=True)
    except Exception:
        pass
    _remove_model_preview(file_id)
    try:
        _safe_remove_thumbnail(str(file_row["thumb_rel"] or ""))
    except Exception:
        pass
    try:
        _cleanup_file_attachments_for_file(int(file_row["id"]))
    except Exception:
        pass

    with closing(get_conn()) as conn:
        conn.execute("DELETE FROM print_ready_project_assets WHERE file_id=?", (int(file_id),))
        conn.execute("DELETE FROM files WHERE id=?", (int(file_id),))
        conn.commit()

    touch_share_used(int(share_row["id"]))
    try:
        log_activity(
            kind="delete",
            action="share-file",
            message="Fil slettet via delingslink",
            level="info",
            folder_path=str(file_row["folder_path"] or ""),
            target=str(file_row["filename"] or f"file-{int(file_id)}"),
            actor="share-link",
            file_id=int(file_id),
        )
    except Exception:
        pass
    return jsonify({"ok": True})


def _tus_options_response() -> Any:
    resp = make_response("", 204)
    for key, value in tus_headers().items():
        resp.headers[key] = value
    resp.headers["Access-Control-Allow-Methods"] = "OPTIONS, POST, HEAD, PATCH"
    resp.headers[
        "Access-Control-Allow-Headers"
    ] = "Tus-Resumable, Upload-Length, Upload-Offset, Upload-Metadata, Content-Type, X-HTTP-Method-Override"
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _finalize_tus_upload(
    upload_id: str,
    meta: Dict[str, Any],
    data_path: Path,
    allow_users_subfolders: bool = False,
) -> Tuple[bool, Optional[sqlite3.Row], str]:
    folder = normalize_folder_path(str(meta.get("folder") or ""))
    filename = str(meta.get("filename") or "")
    uploaded_by = str(meta.get("uploaded_by") or "")
    upload_client_id = str(meta.get("upload_client_id") or "").strip() or None
    try:
        last_modified_ms = int(meta.get("last_modified_ms") or 0)
    except Exception:
        last_modified_ms = 0

    try:
        if not folder_allows_upload_target(folder, allow_users_subfolders=allow_users_subfolders):
            try:
                data_path.unlink(missing_ok=True)
            except Exception:
                pass
            return False, None, "Upload er ikke tilladt i rodmappen."
        ext = str(Path(filename).suffix or "").lower()
        if not _is_allowed_primary_3d_upload(filename):
            reason = _unsupported_primary_3d_upload_error(filename)
            log_rejected_file_type(filename, reason, context="upload-finalize", actor=uploaded_by, folder_path=folder, source="server")
            try:
                data_path.unlink(missing_ok=True)
            except Exception:
                pass
            return False, None, reason
        if ext == ".zip":
            try:
                validate_zip_upload_contents(
                    data_path,
                    filename,
                    log_rejections=True,
                    actor=uploaded_by,
                    folder_path=folder,
                    context="zip-upload",
                )
            except Exception as exc:
                try:
                    data_path.unlink(missing_ok=True)
                except Exception:
                    pass
                log_activity(
                    kind="upload",
                    action="zip-rejected",
                    message=str(exc),
                    level="warning",
                    folder_path=folder,
                    target=filename,
                    actor=uploaded_by,
                )
                return False, None, str(exc)

            owner_user_id: Optional[int] = None
            share_id: Optional[int] = None
            try:
                owner_user_id = int(meta.get("owner_user_id") or 0) or None
            except Exception:
                owner_user_id = None
            try:
                share_id = int(meta.get("share_id") or 0) or None
            except Exception:
                share_id = None

            job_id = _create_zip_job(
                folder_path=folder,
                zip_name=filename,
                created_by=uploaded_by,
                owner_user_id=owner_user_id,
                share_id=share_id,
            )

            queued_zip_path = (TUS_TMP_DIR / f"zipjob-{job_id}-{secrets.token_hex(6)}.zip").resolve()
            if not _is_relative_to(TUS_TMP_DIR, queued_zip_path):
                _set_zip_job_state(job_id, "error", "Ugyldig intern ZIP-sti")
                log_activity(
                    kind="upload",
                    action="error",
                    message="Upload finalize fejlede: Ugyldig intern ZIP-sti",
                    level="error",
                    folder_path=folder,
                    target=filename,
                    actor=uploaded_by,
                    job_id=job_id,
                )
                return False, None, "Upload finalize fejlede: Ugyldig intern ZIP-sti"

            try:
                data_path.replace(queued_zip_path)
            except Exception as exc:
                _set_zip_job_state(job_id, "error", f"Kunne ikke klargøre ZIP-job: {exc}")
                try:
                    data_path.unlink(missing_ok=True)
                except Exception:
                    pass
                log_activity(
                    kind="upload",
                    action="error",
                    message=f"Upload finalize fejlede: {exc}",
                    level="error",
                    folder_path=folder,
                    target=filename,
                    actor=uploaded_by,
                    job_id=job_id,
                )
                return False, None, f"Upload finalize fejlede: {exc}"

            try:
                enqueue_zip_extract_job(
                    {
                        "job_id": job_id,
                        "zip_path": str(queued_zip_path),
                        "base_folder": folder,
                        "uploaded_by": uploaded_by,
                        "upload_client_id": upload_client_id,
                        "last_modified_ms": last_modified_ms,
                        "zip_name": filename,
                    }
                )
            except Exception as exc:
                _set_zip_job_state(job_id, "error", f"Kunne ikke starte ZIP-job: {exc}")
                try:
                    queued_zip_path.unlink(missing_ok=True)
                except Exception:
                    pass
                log_activity(
                    kind="upload",
                    action="error",
                    message=f"Upload finalize fejlede: {exc}",
                    level="error",
                    folder_path=folder,
                    target=filename,
                    actor=uploaded_by,
                    job_id=job_id,
                )
                return False, None, f"Upload finalize fejlede: {exc}"

            row = None
        else:
            row = commit_uploaded_file(
                source_path=data_path,
                folder_path=folder,
                original_name=filename,
                uploaded_by=uploaded_by,
                upload_client_id=upload_client_id,
                last_modified_ms=last_modified_ms,
            )
    except Exception as exc:
        log_activity(
            kind="upload",
            action="error",
            message=f"Upload finalize fejlede: {exc}",
            level="error",
            folder_path=folder,
            target=filename,
            actor=uploaded_by,
        )
        return False, None, f"Upload finalize fejlede: {exc}"

    try:
        _, meta_path = tus_upload_paths(upload_id)
        meta_path.unlink(missing_ok=True)
    except Exception:
        pass

    return True, row, ""


@app.route("/api/upload/tus", methods=["OPTIONS"])
@app.route("/api/upload/tus/<upload_id>", methods=["OPTIONS"])
@login_required
def api_upload_tus_options(upload_id: Optional[str] = None):
    _ = upload_id
    return _tus_options_response()


@app.route("/api/upload/thumbnail-defer/start", methods=["POST"])
@login_required
def api_upload_thumbnail_defer_start():
    body = request.get_json(silent=True) or {}
    token = begin_thumbnail_defer(body.get("token"))
    return jsonify({"ok": True, "token": token})


@app.route("/api/upload/thumbnail-defer/finish", methods=["POST"])
@login_required
def api_upload_thumbnail_defer_finish():
    body = request.get_json(silent=True) or {}
    finish_thumbnail_defer(body.get("token"))
    queued = enqueue_pending_thumbnails_if_ready()
    return jsonify({"ok": True, "queued": queued})


@app.route("/api/upload/tus", methods=["POST"])
@login_required
def api_upload_tus_create():
    fb = tus_require_version()
    if fb:
        return jsonify(fb[0]), fb[1], tus_headers()

    try:
        upload_length = int(str(request.headers.get("Upload-Length") or "0").strip())
    except Exception:
        upload_length = -1
    if upload_length < 0:
        return jsonify({"ok": False, "error": "Invalid Upload-Length"}), 400, tus_headers()

    meta = parse_tus_metadata(str(request.headers.get("Upload-Metadata") or ""))
    filename = str(meta.get("filename") or "").strip()
    if not filename:
        return jsonify({"ok": False, "error": "Missing filename"}), 400, tus_headers()
    if not _is_allowed_primary_3d_upload(filename):
        reason = _unsupported_primary_3d_upload_error(filename)
        log_rejected_file_type(
            filename,
            reason,
            context="upload",
            actor=str(current_user.username or ""),
            folder_path=str(meta.get("folder") or ""),
            source="server",
        )
        return jsonify({"ok": False, "error": reason}), 415, tus_headers()

    if current_user.is_admin:
        folder = normalize_folder_path(str(meta.get("folder") or ""))
        if not folder:
            try:
                folder = ensure_user_storage_ready(current_user)
            except Exception as exc:
                return jsonify({"ok": False, "error": f"Kunne ikke klargøre hjemmemappe: {exc}"}), 500, tus_headers()
    else:
        try:
            folder = resolve_user_upload_folder(
                current_user,
                str(meta.get("folder") or ""),
                str(meta.get("baseFolder") or ""),
            )
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 403, tus_headers()
        except Exception as exc:
            return jsonify({"ok": False, "error": f"Kunne ikke klargøre dagsmappe: {exc}"}), 500, tus_headers()

    folder_perm = permission_for_user_folder(current_user, folder)
    if not permission_allows(folder_perm, "upload"):
        return jsonify({"ok": False, "error": "Ingen upload-adgang til valgt mappe"}), 403, tus_headers()
    if not folder_allows_upload_target(folder, allow_users_subfolders=current_user.is_admin):
        return jsonify({"ok": False, "error": "Upload er ikke tilladt i rodmappen."}), 403, tus_headers()

    try:
        _, abs_folder = folder_abs_path(folder)
        abs_folder.mkdir(parents=True, exist_ok=True)
        ensure_folder_record(folder)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Kan ikke oprette mappe: {exc}"}), 500, tus_headers()

    upload_id = secrets.token_urlsafe(18)
    data_path, _ = tus_upload_paths(upload_id)
    try:
        with data_path.open("wb"):
            pass
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Unable to create upload: {exc}"}), 500, tus_headers()

    try:
        last_modified_ms = int(str(meta.get("lastModified") or "0").strip() or "0")
    except Exception:
        last_modified_ms = 0

    upload_meta: Dict[str, Any] = {
        "id": upload_id,
        "filename": filename,
        "folder": folder,
        "upload_length": upload_length,
        "upload_offset": 0,
        "last_modified_ms": last_modified_ms,
        "uploaded_by": str(current_user.username),
        "upload_client_id": str(meta.get("clientUploadId") or "").strip(),
        "created_at": now_iso(),
        "kind": "user",
        "owner_user_id": int(current_user.id),
    }
    tus_store_meta(upload_id, upload_meta)
    log_activity(
        kind="upload",
        action="started",
        message=f"Upload startet (forventet størrelse: {max(0, upload_length)} bytes)",
        level="info",
        folder_path=folder,
        target=filename,
        actor=str(current_user.username or ""),
    )

    resp = make_response("", 201)
    for key, value in tus_headers().items():
        resp.headers[key] = value
    resp.headers["Location"] = url_for("api_upload_tus_patch", upload_id=upload_id)
    resp.headers["Upload-Offset"] = "0"
    return resp


@app.route("/api/upload/tus/<upload_id>", methods=["HEAD"])
@login_required
def api_upload_tus_head(upload_id: str):
    fb = tus_require_version()
    if fb:
        return jsonify(fb[0]), fb[1], tus_headers()

    meta = tus_load_meta(upload_id)
    if not meta:
        return jsonify({"ok": False, "error": "Upload not found"}), 404, tus_headers()

    if int(meta.get("owner_user_id") or 0) != int(current_user.id):
        return jsonify({"ok": False, "error": "Ingen adgang"}), 403, tus_headers()

    data_path, _ = tus_upload_paths(upload_id)
    offset = int(meta.get("upload_offset") or 0)
    if data_path.exists():
        try:
            offset = int(data_path.stat().st_size)
        except Exception:
            pass

    resp = make_response("", 204)
    for key, value in tus_headers().items():
        resp.headers[key] = value
    resp.headers["Upload-Offset"] = str(max(0, offset))
    resp.headers["Upload-Length"] = str(int(meta.get("upload_length") or 0))
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/upload/tus/<upload_id>", methods=["PATCH"])
@login_required
def api_upload_tus_patch(upload_id: str):
    fb = tus_require_version()
    if fb:
        return jsonify(fb[0]), fb[1], tus_headers()

    ctype = str(request.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    if ctype != "application/offset+octet-stream":
        return jsonify({"ok": False, "error": "Invalid Content-Type"}), 415, tus_headers()

    meta = tus_load_meta(upload_id)
    if not meta:
        return jsonify({"ok": False, "error": "Upload not found"}), 404, tus_headers()

    if int(meta.get("owner_user_id") or 0) != int(current_user.id):
        return jsonify({"ok": False, "error": "Ingen adgang"}), 403, tus_headers()

    data_path, _ = tus_upload_paths(upload_id)
    if not data_path.exists():
        return jsonify({"ok": False, "error": "Upload data missing"}), 410, tus_headers()

    try:
        req_offset = int(str(request.headers.get("Upload-Offset") or "0").strip())
    except Exception:
        return jsonify({"ok": False, "error": "Invalid Upload-Offset"}), 400, tus_headers()

    current_size = int(data_path.stat().st_size)
    if req_offset != current_size:
        resp = make_response("", 409)
        for key, value in tus_headers().items():
            resp.headers[key] = value
        resp.headers["Upload-Offset"] = str(current_size)
        return resp

    body = request.get_data(cache=False, as_text=False) or b""
    try:
        with data_path.open("ab") as fh:
            if body:
                fh.write(body)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Unable to write upload chunk: {exc}"}), 500, tus_headers()

    new_offset = int(data_path.stat().st_size)
    total_length = int(meta.get("upload_length") or 0)
    meta["upload_offset"] = new_offset
    tus_store_meta(upload_id, meta)

    file_row: Optional[sqlite3.Row] = None
    if total_length > 0 and new_offset >= total_length:
        ok, file_row, err = _finalize_tus_upload(
            upload_id,
            meta,
            data_path,
            allow_users_subfolders=current_user.is_admin,
        )
        if not ok:
            return jsonify({"ok": False, "error": err}), 500, tus_headers({"Upload-Offset": str(new_offset)})

    resp = make_response("", 204)
    for key, value in tus_headers().items():
        resp.headers[key] = value
    resp.headers["Upload-Offset"] = str(new_offset)
    resp.headers["Cache-Control"] = "no-store"
    if file_row is not None:
        resp.headers["Upload-File-Id"] = str(int(file_row["id"]))
    return resp


@app.route("/api/upload/tus/<upload_id>", methods=["POST"])
@login_required
def api_upload_tus_override(upload_id: str):
    method_override = str(request.headers.get("X-HTTP-Method-Override") or "").strip().upper()
    if method_override == "PATCH":
        return api_upload_tus_patch(upload_id)
    return jsonify({"ok": False, "error": "Unsupported method"}), 405, tus_headers()


@app.route("/api/share/<token>/upload/tus", methods=["OPTIONS"])
@app.route("/api/share/<token>/upload/tus/<upload_id>", methods=["OPTIONS"])
def api_share_upload_tus_options(token: str, upload_id: Optional[str] = None):
    _ = token
    _ = upload_id
    return _tus_options_response()


@app.route("/api/share/<token>/upload/thumbnail-defer/start", methods=["POST"])
def api_share_upload_thumbnail_defer_start(token: str):
    _share_row, err, _folders = share_access(token, required="upload")
    if err is not None:
        status = 401 if err.get("requires_auth") else 403
        return jsonify(err), status
    body = request.get_json(silent=True) or {}
    defer_token = begin_thumbnail_defer(body.get("token"))
    return jsonify({"ok": True, "token": defer_token})


@app.route("/api/share/<token>/upload/thumbnail-defer/finish", methods=["POST"])
def api_share_upload_thumbnail_defer_finish(token: str):
    _share_row, err, _folders = share_access(token, required="upload")
    if err is not None:
        status = 401 if err.get("requires_auth") else 403
        return jsonify(err), status
    body = request.get_json(silent=True) or {}
    finish_thumbnail_defer(body.get("token"))
    queued = enqueue_pending_thumbnails_if_ready()
    return jsonify({"ok": True, "queued": queued})


@app.route("/api/share/<token>/upload/tus", methods=["POST"])
def api_share_upload_tus_create(token: str):
    fb = tus_require_version()
    if fb:
        return jsonify(fb[0]), fb[1], tus_headers()

    share_row, err, folders = share_access(token, required="upload")
    if err is not None:
        status = 401 if err.get("requires_auth") else 403
        return jsonify(err), status, tus_headers()

    try:
        upload_length = int(str(request.headers.get("Upload-Length") or "0").strip())
    except Exception:
        upload_length = -1
    if upload_length < 0:
        return jsonify({"ok": False, "error": "Invalid Upload-Length"}), 400, tus_headers()

    meta = parse_tus_metadata(str(request.headers.get("Upload-Metadata") or ""))
    filename = str(meta.get("filename") or "").strip()
    if not filename:
        return jsonify({"ok": False, "error": "Missing filename"}), 400, tus_headers()
    if not _is_allowed_primary_3d_upload(filename):
        reason = _unsupported_primary_3d_upload_error(filename)
        visitor_name = str(session.get(share_visitor_key(int(share_row["id"]))) or "").strip()
        log_rejected_file_type(
            filename,
            reason,
            context="share-upload",
            actor=visitor_name or "share-visitor",
            folder_path=str(meta.get("folder") or (folders[0] if folders else "")),
            source="server",
        )
        return jsonify({"ok": False, "error": reason}), 415, tus_headers()

    folder = normalize_folder_path(str(meta.get("folder") or ""))
    if not folder:
        folder = folders[0] if folders else ""

    if not folder_allows_upload_target(folder):
        return jsonify({"ok": False, "error": "Upload er ikke tilladt i rodmappen."}), 403, tus_headers()

    if not share_folder_allowed(folder, folders):
        return jsonify({"ok": False, "error": "Mappen er ikke en del af delingen"}), 403, tus_headers()

    try:
        _, abs_folder = folder_abs_path(folder)
        abs_folder.mkdir(parents=True, exist_ok=True)
        ensure_folder_record(folder)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Kan ikke oprette mappe: {exc}"}), 500, tus_headers()

    upload_id = secrets.token_urlsafe(18)
    data_path, _ = tus_upload_paths(upload_id)
    try:
        with data_path.open("wb"):
            pass
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Unable to create upload: {exc}"}), 500, tus_headers()

    try:
        last_modified_ms = int(str(meta.get("lastModified") or "0").strip() or "0")
    except Exception:
        last_modified_ms = 0

    visitor_name = str(session.get(share_visitor_key(int(share_row["id"]))) or "").strip()
    uploaded_by = visitor_name or "share-visitor"

    upload_meta: Dict[str, Any] = {
        "id": upload_id,
        "filename": filename,
        "folder": folder,
        "upload_length": upload_length,
        "upload_offset": 0,
        "last_modified_ms": last_modified_ms,
        "uploaded_by": uploaded_by,
        "upload_client_id": str(meta.get("clientUploadId") or "").strip(),
        "created_at": now_iso(),
        "kind": "share",
        "share_id": int(share_row["id"]),
        "share_token": str(token),
    }
    tus_store_meta(upload_id, upload_meta)

    resp = make_response("", 201)
    for key, value in tus_headers().items():
        resp.headers[key] = value
    resp.headers["Location"] = url_for("api_share_upload_tus_patch", token=token, upload_id=upload_id)
    resp.headers["Upload-Offset"] = "0"
    return resp


@app.route("/api/share/<token>/upload/tus/<upload_id>", methods=["HEAD"])
def api_share_upload_tus_head(token: str, upload_id: str):
    fb = tus_require_version()
    if fb:
        return jsonify(fb[0]), fb[1], tus_headers()

    meta = tus_load_meta(upload_id)
    if not meta:
        return jsonify({"ok": False, "error": "Upload not found"}), 404, tus_headers()

    if str(meta.get("kind") or "") != "share" or str(meta.get("share_token") or "") != str(token):
        return jsonify({"ok": False, "error": "Upload does not belong to this share"}), 403, tus_headers()

    _, err, _ = share_access(token, required="upload")
    if err is not None:
        status = 401 if err.get("requires_auth") else 403
        return jsonify(err), status, tus_headers()

    data_path, _ = tus_upload_paths(upload_id)
    offset = int(meta.get("upload_offset") or 0)
    if data_path.exists():
        try:
            offset = int(data_path.stat().st_size)
        except Exception:
            pass

    resp = make_response("", 204)
    for key, value in tus_headers().items():
        resp.headers[key] = value
    resp.headers["Upload-Offset"] = str(max(0, offset))
    resp.headers["Upload-Length"] = str(int(meta.get("upload_length") or 0))
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/share/<token>/upload/tus/<upload_id>", methods=["PATCH"])
def api_share_upload_tus_patch(token: str, upload_id: str):
    fb = tus_require_version()
    if fb:
        return jsonify(fb[0]), fb[1], tus_headers()

    ctype = str(request.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    if ctype != "application/offset+octet-stream":
        return jsonify({"ok": False, "error": "Invalid Content-Type"}), 415, tus_headers()

    meta = tus_load_meta(upload_id)
    if not meta:
        return jsonify({"ok": False, "error": "Upload not found"}), 404, tus_headers()

    if str(meta.get("kind") or "") != "share" or str(meta.get("share_token") or "") != str(token):
        return jsonify({"ok": False, "error": "Upload does not belong to this share"}), 403, tus_headers()

    _, err, folders = share_access(token, required="upload")
    if err is not None:
        status = 401 if err.get("requires_auth") else 403
        return jsonify(err), status, tus_headers()

    folder = normalize_folder_path(str(meta.get("folder") or ""))
    if not folder_allows_upload_target(folder):
        return jsonify({"ok": False, "error": "Upload er ikke tilladt i rodmappen."}), 403, tus_headers()
    if not share_folder_allowed(folder, folders):
        return jsonify({"ok": False, "error": "Mappen er ikke en del af delingen"}), 403, tus_headers()

    data_path, _ = tus_upload_paths(upload_id)
    if not data_path.exists():
        return jsonify({"ok": False, "error": "Upload data missing"}), 410, tus_headers()

    try:
        req_offset = int(str(request.headers.get("Upload-Offset") or "0").strip())
    except Exception:
        return jsonify({"ok": False, "error": "Invalid Upload-Offset"}), 400, tus_headers()

    current_size = int(data_path.stat().st_size)
    if req_offset != current_size:
        resp = make_response("", 409)
        for key, value in tus_headers().items():
            resp.headers[key] = value
        resp.headers["Upload-Offset"] = str(current_size)
        return resp

    body = request.get_data(cache=False, as_text=False) or b""
    try:
        with data_path.open("ab") as fh:
            if body:
                fh.write(body)
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Unable to write upload chunk: {exc}"}), 500, tus_headers()

    new_offset = int(data_path.stat().st_size)
    total_length = int(meta.get("upload_length") or 0)
    meta["upload_offset"] = new_offset
    tus_store_meta(upload_id, meta)

    file_row: Optional[sqlite3.Row] = None
    if total_length > 0 and new_offset >= total_length:
        ok, file_row, err_msg = _finalize_tus_upload(upload_id, meta, data_path)
        if not ok:
            return jsonify({"ok": False, "error": err_msg}), 500, tus_headers({"Upload-Offset": str(new_offset)})

    resp = make_response("", 204)
    for key, value in tus_headers().items():
        resp.headers[key] = value
    resp.headers["Upload-Offset"] = str(new_offset)
    resp.headers["Cache-Control"] = "no-store"
    if file_row is not None:
        resp.headers["Upload-File-Id"] = str(int(file_row["id"]))
    return resp


@app.route("/api/share/<token>/upload/tus/<upload_id>", methods=["POST"])
def api_share_upload_tus_override(token: str, upload_id: str):
    method_override = str(request.headers.get("X-HTTP-Method-Override") or "").strip().upper()
    if method_override == "PATCH":
        return api_share_upload_tus_patch(token, upload_id)
    return jsonify({"ok": False, "error": "Unsupported method"}), 405, tus_headers()


try:
    _bootstrap_thumbnail_queue()
except Exception as exc:
    print(f"[startup] thumbnail queue bootstrap skipped: {exc}", flush=True)




import sys
import printer_api
printer_api.register(sys.modules[__name__])
filament_profiles.register(sys.modules[__name__])
slice_project_api.register(sys.modules[__name__])

from hub_session_guard import install as install_hub_session_guard
app.extensions['hub_session_call'] = lambda *args, **kwargs: _hub_api(*args, **kwargs)
install_hub_session_guard(app, managed=lambda: bool(_FJORDHUB_URL and _FJORDHUB_API_KEY),
    subject=lambda: ({'id': session.get('hub_user_id'), 'username': current_user.username} if current_user.is_authenticated else None), revoke=logout_user)

if __name__ == "__main__":
    resume_slice_queue()
    port = int(str(os.getenv("APP_PORT", "8080")) or "8080")
    app.run(host="0.0.0.0", port=port, debug=False)
