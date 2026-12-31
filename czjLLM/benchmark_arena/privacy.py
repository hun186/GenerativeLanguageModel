"""Payload release checks for explicitly requested local exports."""

import ipaddress
import re
from urllib.parse import urlsplit


_CREDENTIAL = re.compile(
    r"(?i)-----BEGIN [A-Z ]*PRIVATE KEY-----|\bBearer\s+[A-Za-z0-9._~+/-]{8,}"
    r"|\b(?:api[_ -]?key|access[_ -]?token|password)\s*['\"]?\s*[:=]\s*['\"]?[^\s,;}]{6,}"
    r"|\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"
)
_URL = re.compile(r"(?i)https?://[^\s<>\"']+")
_PATH = re.compile(r"(?i)(?<![\w:/])(?:[a-z]:[\\/]|\\\\)[^\s]+"
                   r"|(?<![\w:/])/(?:[^\s/]+/)+[^\s]+")
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")


def payload_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from payload_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from payload_strings(item)


def _private_host(host):
    if not host:
        return True
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        host = host.lower().rstrip(".")
        return ("." not in host or bool(re.fullmatch(r"[0-9.]+", host))
                or host.endswith((".local", ".lan", ".internal", ".localhost", ".intranet")))


def protected_terms(specs):
    """Runtime values only. The manifest stores the leak verdict, never this list."""
    values = set()
    for spec in specs:
        credential = spec.get("api_key")
        if isinstance(credential, str) and credential and credential != "EMPTY":
            values.add(credential)
        for endpoint in spec["base_url"]:
            parts = urlsplit(endpoint)
            values.update(term for term in (endpoint, parts.hostname) if term)
    return tuple(sorted(values))


def unsafe_payload(value, literals=()):
    for text in payload_strings(value):
        if _CREDENTIAL.search(text) or _PATH.search(text) or any(literal in text for literal in literals):
            return True
        for url in _URL.findall(text):
            try:
                parsed = urlsplit(url)
                if _private_host(parsed.hostname) or parsed.username or parsed.password:
                    return True
            except ValueError:
                return True
        for value in _IPV4.findall(text):
            try:
                if not ipaddress.ip_address(value).is_global:
                    return True
            except ValueError:
                continue
    return False


def exposes_model(value, identities):
    terms = [re.compile(r"(?<![A-Za-z0-9])" + re.escape(label) + r"(?![A-Za-z0-9])", re.I)
             for label in set(identities)]
    return any(regex.search(text) for text in payload_strings(value) for regex in terms)
