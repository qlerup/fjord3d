"""User-initiated MakerWorld imports. Bambu's community-documented API can change.

Only the Bambu API sees the user's access token. A fresh, unauthenticated
transport reads the short-lived HTTPS file URL, with no redirects or retries.
"""

import http.client
import http.cookiejar
import json
import re
import stat
import time
import zipfile
import zlib
from contextlib import contextmanager
from urllib import error, parse, request
from xml.parsers import expat

API = "https://api.bambulab.com/v1"
WEB = "https://bambulab.com"
LOGIN = API + "/user-service/user/login"
MAX_DOWNLOAD = 512 * 1024**2
MAX_EXPANDED = 2 * 1024**3
MAX_XML = 1024**3
MAX_ENTRIES = 4096
MAX_SECONDS = 75
AGENT = "Fjord3D/1.0"
RETRY = "MakerWorld svarer ikke lige nu. Prøv igen senere."
CHECK = "Bambu Lab kræver en ekstra kontrol. Åbn modellen på MakerWorld, og hent 3MF-filen der."
BAD_FILE = "Filen er ikke et gyldigt 3MF-projekt. Vælg en anden printprofil."
EXPIRED = "Din Bambu-forbindelse er udløbet. Log ind igen."
MISSING = "Printprofilen findes ikke længere på modellen. Hent profilerne igen."
S3 = re.compile(r"(?:[a-z0-9][a-z0-9.-]*\.)?s3(?:[.-][a-z0-9-]+)?\.amazonaws\.com")


class MakerWorldError(ValueError):
    """Only these messages are safe to display. Never forward provider bodies or URLs."""

    def __init__(self, message, status=502, reason="unavailable"):
        super().__init__(message)
        self.status = status
        self.reason = reason


def ids_from_url(url):
    if not isinstance(url, str) or len(url) > 2048:
        raise MakerWorldError("Indsæt et MakerWorld-link.", 400, "link")
    try:
        parts = parse.urlsplit(url.strip())
    except ValueError:
        raise MakerWorldError("Indsæt et MakerWorld-link.", 400, "link") from None
    if parts.scheme not in ("https", "http") or parts.netloc.lower() not in (
        "makerworld.com",
        "www.makerworld.com",
    ):
        raise MakerWorldError("Indsæt et MakerWorld-link.", 400, "link")
    match = re.fullmatch(r"/(?:[a-zA-Z_-]{2,12}/)?models/([1-9][0-9]{0,15})(?:[-/].*)?", parts.path)
    if not match:
        raise MakerWorldError("Indsæt linket til en model på MakerWorld.", 400, "link")
    profile = re.search(
        r"(?:^|[&?])profileId[-=]([1-9][0-9]{0,15})(?:$|[&/?])",
        parts.fragment + "&" + parts.query,
        re.IGNORECASE,
    )
    return int(match[1]), int(profile[1]) if profile else None


def source_link(design, instance=None):
    suffix = f"#profileId-{int(instance)}" if instance else ""
    return f"https://makerworld.com/en/models/{int(design)}{suffix}"


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _transport(cookies=None):
    handlers = [_NoRedirect()]
    if cookies is not None:
        handlers.append(request.HTTPCookieProcessor(cookies))
    return request.build_opener(*handlers)


def _problem(status, action):
    if status == 429:
        return MakerWorldError("Bambu Lab har sat en midlertidig grænse. Prøv igen senere.", 429, "limited")
    if status == 403:
        if action == "ticket":
            return MakerWorldError(
                "Bambu Lab afviste hentningen. Kontrollér adgangen på MakerWorld.", 403, "denied"
            )
        return MakerWorldError(CHECK, 403, "challenge")
    if action == "ticket" and status == 401:
        return MakerWorldError(EXPIRED, 409, "expired")
    if action == "login" and status in (400, 401, 422):
        return MakerWorldError(
            "Bambu Lab kunne ikke godkende dit login. Kontrollér oplysningerne.", 400, "login"
        )
    if action == "code" and status in (400, 401, 422):
        return MakerWorldError("Koden blev ikke godkendt. Tjek koden, eller log ind igen.", 400, "code")
    if action == "file" and status in (401, 404, 410):
        return MakerWorldError("Hentelinket er udløbet. Prøv at hente profilen igen.", 409, "file")
    if status == 404:
        return MakerWorldError(
            MISSING if action == "ticket" else "Modellen blev ikke fundet på MakerWorld.", 404, "missing"
        )
    return MakerWorldError(RETRY)


@contextmanager
def _response(req, action, *, cookies=None, timeout=12):
    try:
        with _transport(cookies).open(req, timeout=timeout) as response:
            if response.status != 200:
                raise _problem(response.status, action)
            yield response
    except error.HTTPError as exc:
        exc.close()
        raise _problem(exc.code, action) from None
    except MakerWorldError:
        raise
    except (OSError, EOFError, ValueError, http.client.HTTPException):
        raise MakerWorldError(RETRY) from None


def _json(url, *, action="public", body=None, headers=None, cookies=None):
    http_headers = {"Accept": "application/json", "User-Agent": AGENT, **(headers or {})}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        http_headers["Content-Type"] = "application/json"
    req = request.Request(url, data=data, headers=http_headers)
    limit = 4_000_000 if action == "public" else 128_000
    with _response(req, action, cookies=cookies) as response:
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise MakerWorldError(RETRY)
    if raw.lstrip().startswith(b"<"):
        raise MakerWorldError(CHECK, 403, "challenge")
    try:
        result = json.loads(raw)
    except (ValueError, RecursionError):
        raise MakerWorldError(RETRY) from None
    if not isinstance(result, dict):
        raise MakerWorldError(RETRY)
    return result


def design(design_id):
    model = f"{API}/design-service/design/{int(design_id)}"
    data = _json(model + "?trafficSource=browse&visitHistory=false")
    if str(data.get("id")) != str(design_id):
        raise MakerWorldError("Modellen blev ikke fundet på MakerWorld.", 404, "missing")
    # The design contains a shortlist. The separate results can contain the
    # default or linked instance even when it is missing from that shortlist.
    choices = {}
    for item in data.get("instances") or []:
        if isinstance(item, dict) and type(item.get("id")) is int and item["id"] > 0:
            choices[item["id"]] = item
    try:
        listing = _json(model + "/instances")
    except MakerWorldError:
        if not choices:
            raise
        listing = {}
    for hit in listing.get("hits") or []:
        if not isinstance(hit, dict) or type(hit.get("id")) is not int or hit["id"] < 1:
            continue
        detail = hit.get("detail") if isinstance(hit.get("detail"), dict) else {}
        item = {
            **detail,
            **{k: hit[k] for k in ("id", "profileId", "title", "cover", "pictures") if hit.get(k)},
        }
        item["instanceCreator"] = hit.get("creator") or detail.get("instanceCreator")
        choices.setdefault(hit["id"], item)
    data["instances"] = list(choices.values())
    return data


def _cookie(jar, name):
    return next((cookie.value for cookie in jar if cookie.name == name and not cookie.is_expired()), "")


def sign_in(account, password):
    result = _json(LOGIN, action="login", body={"account": account, "password": password})
    if result.get("loginType") == "verifyCode":
        return {"method": "email", "challenge": account}
    if result.get("loginType") == "tfa" or result.get("tfaKey"):
        key = result.get("tfaKey")
        if not isinstance(key, str) or not 1 <= len(key) <= 8192:
            raise MakerWorldError(RETRY)
        return {"method": "totp", "challenge": key}
    return _access(result, "login")


def confirm(method, challenge, code):
    if method == "email":
        return _access(_json(LOGIN, action="code", body={"account": challenge, "code": code}), "code")
    if method != "totp":
        raise _problem(400, "code")
    jar = http.cookiejar.CookieJar()
    # Honour Bambu's CSRF cookie/header pair for its authenticator form.
    csrf_req = request.Request(WEB + "/api/csrf", headers={"User-Agent": AGENT})
    with _response(csrf_req, "code", cookies=jar) as response:
        response.read(4096)
    csrf = _cookie(jar, "bbl_csrf_token")
    if not csrf:
        raise MakerWorldError(CHECK, 403, "challenge")
    result = _json(
        WEB + "/api/sign-in/tfa",
        action="code",
        cookies=jar,
        body={"tfaKey": challenge, "tfaCode": code},
        headers={"x-bbl-csrf-token": csrf, "Origin": WEB, "Referer": WEB + "/en/sign-in"},
    )
    if not result.get("accessToken"):
        result["accessToken"] = result.get("token") or _cookie(jar, "token") or _cookie(jar, "accessToken")
    return _access(result, "code")


def _access(result, action):
    token = result.get("accessToken")
    if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,16384}", token):
        if result.get("captcha") or result.get("loginType") == "captcha":
            raise MakerWorldError(CHECK, 403, "challenge")
        raise _problem(400, action)
    expiry = result.get("expiresIn")
    lifetime = 90 * 86400
    if type(expiry) is int and expiry > 0:
        lifetime = min(lifetime, expiry)
    return {"token": token, "lifetime": lifetime}


def _download_url(model, instance, token):
    def ticket_for(url):
        response = _json(url, action="ticket", headers={"Authorization": "Bearer " + token})
        code = str(response.get("code") or "0")
        if code in ("401", "403", "404", "429"):
            raise _problem(int(code), "ticket")
        if response.get("error") or response.get("success") is False or code not in ("0", "200"):
            raise MakerWorldError(RETRY)
        return response.get("url")

    url = f"{API}/design-service/instance/{int(instance['id'])}/f3mf?type=download"
    signed = ticket_for(url)
    if not signed:
        # Older profiles may only supply a file via the profile id, which
        # differs from the instance in the model URL. Never retry a denial.
        mid, pid = model.get("model_id"), instance.get("profile_id")
        if (
            type(pid) is int
            and pid > 0
            and isinstance(mid, str)
            and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", mid)
        ):
            signed = ticket_for(f"{API}/iot-service/api/user/profile/{pid}?model_id={mid}")
    if not isinstance(signed, str) or not signed:
        raise MakerWorldError(
            "MakerWorld gav ingen 3MF-fil. Vælg en anden profil, eller åbn MakerWorld.", 409, "file"
        )
    if len(signed) > 16384 or not re.fullmatch(r"[!-~]+", signed) or "\\" in signed:
        raise MakerWorldError(BAD_FILE)
    try:
        parsed = parse.urlsplit(signed)
        host = parsed.hostname or ""
    except ValueError:
        raise MakerWorldError(BAD_FILE) from None
    if (
        parsed.scheme != "https"
        or not parsed.path.startswith("/")
        or parsed.fragment
        or parsed.netloc.lower() not in (host, host + ":443")
        or not (
            host in {"makerworld.bblmw.com", "makerworld.com", "files.bambulab.com"} or S3.fullmatch(host)
        )
    ):
        raise MakerWorldError("MakerWorld returnerede et ukendt hentelink.", 502, "file")
    return signed


def download(model, instance, token, target):
    signed = _download_url(model, instance, token)
    req = request.Request(signed, headers={"User-Agent": AGENT, "Accept-Encoding": "identity"})
    deadline = time.monotonic() + MAX_SECONDS
    with _response(req, "file", timeout=20) as response:
        length = response.headers.get("Content-Length")
        expected = int(length) if length is not None else None
        total = 0
        with target.open("xb") as stream:
            while True:
                if max(total, expected or 0) > MAX_DOWNLOAD:
                    raise MakerWorldError("3MF-filen er større end 512 MB.", 413, "large")
                if time.monotonic() > deadline:
                    raise MakerWorldError("Hentningen tog for lang tid. Prøv igen.", 504, "timeout")
                block = response.read(512 * 1024)
                if not block:
                    break
                total += len(block)
                if total <= MAX_DOWNLOAD:
                    stream.write(block)
        if not total or (expected is not None and total != expected):
            raise MakerWorldError("Hentningen blev afbrudt. Prøv igen.", 502, "file")
    validate_project(target)


def validate_project(path):
    """Check the container and the main model without extracting archive paths."""
    invalid = MakerWorldError(BAD_FILE, 422, "file")
    try:
        with zipfile.ZipFile(path) as archive:
            members = archive.infolist()
            if not 1 <= len(members) <= MAX_ENTRIES or sum(m.file_size for m in members) > MAX_EXPANDED:
                raise invalid
            files = {}
            xml_bytes = 0
            for member in members:
                key = member.filename.lower()
                if (
                    key in files
                    or not key
                    or member.orig_filename != member.filename
                    or stat.S_ISLNK(member.external_attr >> 16)
                    or member.flag_bits & 1
                    or key.startswith("/")
                    or ":" in key
                    or "\\" in key
                    or ".." in key.split("/")
                    or key.endswith((".gcode", ".gco", ".bgcode"))
                    or member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                ):
                    raise invalid
                files[key] = member
                if key.endswith(".model"):
                    xml_bytes += member.file_size
            main = files.get("3d/3dmodel.model")
            if not main or "[content_types].xml" not in files or xml_bytes > MAX_XML:
                raise invalid

            stack = []
            objects = set()
            items = set()

            def tag(name, attrs):
                name = name.rsplit("}", 1)[-1]
                if (not stack and name != "model") or len(stack) >= 128:
                    raise invalid
                if name == "object" and stack == ["model", "resources"] and attrs.get("id"):
                    objects.add(attrs["id"])
                if name == "item" and stack == ["model", "build"] and attrs.get("objectid"):
                    items.add(attrs["objectid"])
                if len(objects) + len(items) > 100_000:
                    raise invalid
                stack.append(name)

            def reject(*args):
                raise invalid

            parser = expat.ParserCreate(namespace_separator="}")
            parser.StartDoctypeDeclHandler = reject
            parser.StartElementHandler = tag
            parser.EndElementHandler = lambda _: stack.pop()
            with archive.open(main) as stream:
                while data := stream.read(1024**2):
                    parser.Parse(data, False)
                parser.Parse(b"", True)
            if not items or not items.issubset(objects):
                raise invalid
            # Reading to EOF checks the CRC. The main XML has already been checked.
            for entry in members:
                if entry is not main:
                    with archive.open(entry) as stream:
                        while stream.read(1024**2):
                            pass
    except MakerWorldError:
        raise
    except (
        OSError,
        EOFError,
        RuntimeError,
        ValueError,
        zipfile.BadZipFile,
        zlib.error,
        expat.ExpatError,
        LookupError,
    ) as exc:
        raise invalid from exc
