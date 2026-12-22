"""ICE servers for live proctoring video.

A browser uses STUN to learn its public address and TURN to relay the video
when no direct path exists: symmetric NAT, blocked UDP, or a firewall that
allows little more than port 443. TURN credentials are made per request and
expire, so nothing secret ships in the frontend bundle.

Settings, all optional (deploy/README.md, "Live proctoring video"):

PROCTORING_STUN_URLS
    Comma-separated stun: or stuns: URLs, or "none". Unset means Google's
    public STUN servers, which is what the app always used.
PROCTORING_TURN_PROVIDER
    none (the default), shared-secret or cloudflare.
    shared-secret: a TURN server you run, such as coturn with use-auth-secret.
    It needs PROCTORING_TURN_URLS and PROCTORING_TURN_SECRET.
    cloudflare: Cloudflare Realtime TURN. It needs PROCTORING_TURN_KEY_ID and
    PROCTORING_TURN_KEY_SECRET, the TURN key's ID and secret (Realtime > TURN
    Server in the Cloudflare dashboard).
PROCTORING_TURN_TTL_SECONDS
    How long credentials last: 600 to 172800, default 7200. Keep it longer
    than an assessment, because a relay cannot renew expired credentials.
PROCTORING_ICE_TRANSPORT_POLICY
    all (the default) or relay. relay sends all video through the TURN server,
    so neither side ever learns the other's IP address.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

DEFAULT_STUN_URLS = (
    "stun:stun.l.google.com:19302",
    "stun:stun1.l.google.com:19302",
)
PROVIDERS = ("none", "shared-secret", "cloudflare")
POLICIES = ("all", "relay")
DEFAULT_TTL_SECONDS = 18_000
MIN_TTL_SECONDS = 600
# Cloudflare refuses credentials that last more than 48 hours.
MAX_TTL_SECONDS = 172_800
MIN_SECRET_LENGTH = 16
# Cloudflare credentials are reused while they have at least this long left:
# longer than the longest assessment (240 minutes) plus a margin.
CLOUDFLARE_REUSE_SECONDS = 250 * 60
CLOUDFLARE_URL = (
    "https://rtc.live.cloudflare.com/v1/turn/keys/{key_id}"
    "/credentials/generate-ice-servers"
)
CLOUDFLARE_TIMEOUT_SECONDS = 5
MAX_RESPONSE_BYTES = 64 * 1024
SIDES = ("candidate", "staff")

_ICE_URL = re.compile(
    r"(?P<scheme>stuns?|turns?):"
    r"(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])"
    r"(?::\d{1,5})?"
    r"(?:\?transport=(?:udp|tcp))?"
)
_KEY_ID = re.compile(r"[A-Za-z0-9_-]{8,128}")


class TurnUnavailable(RuntimeError):
    """The TURN provider gave no usable credentials this time."""


@dataclass(frozen=True)
class IceSettings:
    stun_urls: tuple[str, ...]
    provider: str
    policy: str
    ttl: int
    turn_urls: tuple[str, ...] = ()
    secret: str = field(default="", repr=False)
    key_id: str = ""
    key_secret: str = field(default="", repr=False)
    problems: tuple[str, ...] = ()


def _url_list(value: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in value.split(",") if part.strip())


def _invalid_urls(urls, schemes) -> list[str]:
    invalid = []
    for url in urls:
        match = _ICE_URL.fullmatch(url)
        if not match or match.group("scheme") not in schemes:
            invalid.append(url)
    return invalid


def load_settings(environ=os.environ) -> IceSettings:
    """Read the settings and list what is wrong with them, without raising."""

    problems = []

    raw_stun = environ.get("PROCTORING_STUN_URLS")
    if raw_stun is None:
        stun_urls = DEFAULT_STUN_URLS
    elif raw_stun.strip().lower() in {"", "none"}:
        stun_urls = ()
    else:
        stun_urls = _url_list(raw_stun)
        invalid = _invalid_urls(stun_urls, {"stun", "stuns"})
        if invalid:
            problems.append("PROCTORING_STUN_URLS has URLs that are not stun: or stuns: URLs")
            stun_urls = tuple(url for url in stun_urls if url not in invalid)

    provider = environ.get("PROCTORING_TURN_PROVIDER", "none").strip().lower() or "none"
    if provider not in PROVIDERS:
        problems.append("PROCTORING_TURN_PROVIDER must be none, shared-secret or cloudflare")
        provider = "none"

    policy = environ.get("PROCTORING_ICE_TRANSPORT_POLICY", "all").strip().lower() or "all"
    if policy not in POLICIES:
        problems.append("PROCTORING_ICE_TRANSPORT_POLICY must be all or relay")
        policy = "all"
    elif policy == "relay" and provider == "none":
        problems.append("PROCTORING_ICE_TRANSPORT_POLICY=relay needs a TURN provider")

    raw_ttl = environ.get("PROCTORING_TURN_TTL_SECONDS", "").strip()
    ttl = DEFAULT_TTL_SECONDS
    if raw_ttl:
        try:
            ttl = int(raw_ttl)
        except ValueError:
            ttl = -1
        if not MIN_TTL_SECONDS <= ttl <= MAX_TTL_SECONDS:
            problems.append(
                f"PROCTORING_TURN_TTL_SECONDS must be {MIN_TTL_SECONDS} to {MAX_TTL_SECONDS}"
            )
            ttl = DEFAULT_TTL_SECONDS

    turn_urls: tuple[str, ...] = ()
    secret = ""
    key_id = ""
    key_secret = ""
    if provider == "shared-secret":
        turn_urls = _url_list(environ.get("PROCTORING_TURN_URLS", ""))
        if not turn_urls:
            problems.append("PROCTORING_TURN_URLS is required for shared-secret")
        elif _invalid_urls(turn_urls, {"turn", "turns"}):
            problems.append("PROCTORING_TURN_URLS has URLs that are not turn: or turns: URLs")
        secret = environ.get("PROCTORING_TURN_SECRET", "").strip()
        if len(secret) < MIN_SECRET_LENGTH:
            problems.append(
                f"PROCTORING_TURN_SECRET must have at least {MIN_SECRET_LENGTH} characters"
            )
    elif provider == "cloudflare":
        key_id = environ.get("PROCTORING_TURN_KEY_ID", "").strip()
        if not _KEY_ID.fullmatch(key_id):
            problems.append("PROCTORING_TURN_KEY_ID must be the TURN key's ID")
        key_secret = environ.get("PROCTORING_TURN_KEY_SECRET", "").strip()
        if not key_secret or any(character.isspace() for character in key_secret):
            problems.append("PROCTORING_TURN_KEY_SECRET must be the TURN key's secret")

    return IceSettings(
        stun_urls=stun_urls,
        provider=provider,
        policy=policy,
        ttl=ttl,
        turn_urls=turn_urls,
        secret=secret,
        key_id=key_id,
        key_secret=key_secret,
        problems=tuple(problems),
    )


def relay_status(environ=os.environ) -> str:
    """off, on or misconfigured: safe to show publicly (no names or secrets)."""

    settings = load_settings(environ)
    if settings.problems:
        return "misconfigured"
    return "off" if settings.provider == "none" else "on"


_reported_problems: set[tuple[str, ...]] = set()
_report_lock = threading.Lock()


def _report_problems(problems: tuple[str, ...]) -> None:
    with _report_lock:
        if problems in _reported_problems:
            return
        _reported_problems.add(problems)
    logger.error(
        "Live proctoring video settings are wrong, so the TURN relay is off: %s",
        "; ".join(problems),
    )


def report_settings_problems(environ=os.environ) -> None:
    """Log wrong settings once, at startup, instead of at the first video call."""

    problems = load_settings(environ).problems
    if problems:
        _report_problems(problems)


def shared_secret_credentials(secret: str, user: str, expires_at: int) -> tuple[str, str]:
    """TURN REST API credentials, as coturn's use-auth-secret checks them.

    The username is "<expiry unix time>:<user>"; the password is
    base64(HMAC-SHA1(secret, username)).
    """

    username = f"{expires_at}:{user}"
    digest = hmac.new(secret.encode(), username.encode(), hashlib.sha1).digest()
    return username, base64.b64encode(digest).decode("ascii")


def _post_json(url: str, token: str, body: dict) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "HireSense",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=CLOUDFLARE_TIMEOUT_SECONDS) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise TurnUnavailable(f"Cloudflare answered HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError) as exc:
        raise TurnUnavailable(f"Cloudflare could not be reached: {type(exc).__name__}") from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise TurnUnavailable("Cloudflare's answer was too large")
    try:
        return json.loads(raw)
    except ValueError:
        raise TurnUnavailable("Cloudflare's answer was not JSON") from None


def parse_ice_servers(payload) -> list[dict]:
    """Check a provider's iceServers and keep only the fields browsers need."""

    servers = payload.get("iceServers") if isinstance(payload, dict) else None
    if isinstance(servers, dict):
        # Cloudflare's older credentials/generate endpoint returns one object.
        servers = [servers]
    if not isinstance(servers, list) or not servers:
        raise TurnUnavailable("the answer has no iceServers")
    parsed = []
    for entry in servers:
        if not isinstance(entry, dict):
            raise TurnUnavailable("an ICE server entry is not an object")
        urls = entry.get("urls")
        if isinstance(urls, str):
            urls = [urls]
        if (
            not isinstance(urls, list)
            or not urls
            or not all(isinstance(url, str) for url in urls)
            or _invalid_urls(urls, {"stun", "stuns", "turn", "turns"})
        ):
            raise TurnUnavailable("an ICE server entry has invalid urls")
        server = {"urls": list(urls)}
        if any(url.startswith(("turn:", "turns:")) for url in urls):
            username = entry.get("username")
            credential = entry.get("credential")
            if not (
                isinstance(username, str) and username
                and isinstance(credential, str) and credential
            ):
                raise TurnUnavailable("a TURN entry has no username or credential")
            server["username"] = username
            server["credential"] = credential
        parsed.append(server)
    if not any("credential" in server for server in parsed):
        raise TurnUnavailable("the answer has no TURN server")
    return parsed


_cloudflare_cache: dict[tuple[int, str], tuple[int, list[dict]]] = {}
_cloudflare_lock = threading.Lock()


def _cloudflare_servers(settings, assessment_id, side, now, post) -> tuple[list[dict], int]:
    key = (assessment_id, side)
    with _cloudflare_lock:
        cached = _cloudflare_cache.get(key)
        if cached and cached[0] - now >= min(CLOUDFLARE_REUSE_SECONDS, settings.ttl * 5 // 6):
            return cached[1], cached[0]

    payload = post(
        CLOUDFLARE_URL.format(key_id=settings.key_id),
        settings.key_secret,
        # The identifier groups usage in Cloudflare's analytics; it names no person.
        {"ttl": settings.ttl, "customIdentifier": f"hiresense-a{assessment_id}"},
    )
    servers = parse_ice_servers(payload)
    expires_at = now + settings.ttl
    with _cloudflare_lock:
        for stale in [k for k, (expiry, _) in _cloudflare_cache.items() if expiry <= now]:
            del _cloudflare_cache[stale]
        _cloudflare_cache[key] = (expires_at, servers)
    return servers, expires_at


def ice_configuration(assessment_id: int, side: str, *, environ=os.environ, now=None, post=None) -> dict:
    """The RTCPeerConnection settings for one side of one assessment.

    Never raises for a provider problem: without a relay the answer still has
    the STUN servers, and "relay" is false.
    """

    if side not in SIDES:
        raise ValueError("side must be candidate or staff")
    settings = load_settings(environ)
    now = int(time.time() if now is None else now)
    servers = [{"urls": list(settings.stun_urls)}] if settings.stun_urls else []
    expires_at = None

    if settings.problems:
        _report_problems(settings.problems)
    elif settings.provider == "shared-secret":
        expires_at = now + settings.ttl
        username, credential = shared_secret_credentials(
            settings.secret, f"hiresense-{side}-{assessment_id}", expires_at
        )
        servers.append({
            "urls": list(settings.turn_urls),
            "username": username,
            "credential": credential,
        })
    elif settings.provider == "cloudflare":
        try:
            relay_servers, expires_at = _cloudflare_servers(
                settings, assessment_id, side, now, post or _post_json
            )
        except TurnUnavailable as exc:
            logger.warning(
                "Cloudflare TURN credentials unavailable for assessment %s: %s",
                assessment_id,
                exc,
            )
        else:
            servers.extend(relay_servers)

    return {
        "iceServers": servers,
        "iceTransportPolicy": settings.policy,
        "expiresAt": expires_at,
        "relay": expires_at is not None,
    }
