"""Prepare an isolated #313 H100 run and report observable preflight evidence."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import ssl
import sqlite3
import subprocess
from urllib.parse import urlsplit

import httpx

from czjLLM.es_mode.quality_runtime_store import QualityRuntimeStore, read_ledger_key
from czjLLM.model_configs.model_probe_utils import probe_model_endpoint

_ROOT = Path(__file__).resolve().parents[2]
_FIELDS = {
    "revision", "es_url", "es_index", "es_cluster_uuid", "es_index_uuid", "es_ca_file",
    "model_url", "model_name", "model_ca_file", "ledger_file", "key_file",
}
_PATHS = ("es_ca_file", "model_ca_file", "ledger_file", "key_file")


class PreflightRefused(ValueError):
    pass


def _require(condition, reason):
    if not condition:
        raise PreflightRefused(reason)


def _validate_url(url, *, allow_path):
    parsed = urlsplit(url)
    _require(
        parsed.scheme == "https" and parsed.hostname and not parsed.username
        and parsed.password is None and "@" not in parsed.netloc
        and not any(character in url for character in "?#\\\r\n\t")
        and (allow_path or parsed.path in ("", "/")),
        "strict_https_required",
    )
    _ = parsed.port


def _load_profile(path):
    try:
        with path.open("rb") as stream:
            raw = stream.read(16_385)
        _require(len(raw) <= 16_384, "invalid_profile")
        cfg = json.loads(raw)
        _require(type(cfg) is dict and set(cfg) == _FIELDS and all(
            type(value) is str and value.strip() == value and value for value in cfg.values()
        ), "invalid_profile")
        _require(re.fullmatch(r"[a-f0-9]{40}", cfg["revision"]), "invalid_revision")
        _require(re.fullmatch(r"czjllm-e2e-[a-z0-9][a-z0-9-]{0,61}", cfg["es_index"]),
                 "isolated_index_required")
        _require(all(re.fullmatch(r"[A-Za-z0-9_-]{8,80}", cfg[name])
                     for name in ("es_cluster_uuid", "es_index_uuid")), "invalid_es_identity")
        _validate_url(cfg["es_url"], allow_path=False)
        _validate_url(cfg["model_url"], allow_path=True)
        for name in _PATHS:
            cfg[name] = Path(os.path.abspath(path.parent / cfg[name]))
        local = {cfg["ledger_file"], cfg["key_file"]}
        _require(len(local) == 2 and not local.intersection(
            {cfg["es_ca_file"], cfg["model_ca_file"]}), "path_overlap")
        return cfg
    except PreflightRefused:
        raise
    except (OSError, ValueError, RecursionError):
        raise PreflightRefused("invalid_profile") from None


def _command(args, *, git=False):
    options = {"cwd": _ROOT} if git else {}
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=10,
                          **options).stdout.strip()


def _verify_checkout(revision):
    try:
        head = _command(["git", "rev-parse", "HEAD"], git=True)
        status = _command(["git", "status", "--porcelain=v1"], git=True)
        _require(head == revision and not status, "wrong_or_dirty_checkout")
    except (OSError, subprocess.SubprocessError) as exc:
        raise PreflightRefused("checkout_unavailable") from exc


def _h100_inventory():
    try:
        devices = _command([
            "nvidia-smi", "--query-gpu=name,driver_version", "--format=csv,noheader",
        ]).splitlines()
    except (OSError, subprocess.SubprocessError):
        raise PreflightRefused("gpu_inventory_unavailable") from None
    drivers = []
    for device in devices:
        name, _, driver = device.rpartition(",")
        if re.search(r"\bH100\b", name, re.I):
            driver = driver.strip()
            _require(re.fullmatch(r"\d+(?:\.\d+){1,3}", driver), "gpu_inventory_unavailable")
            drivers.append(driver)
    _require(drivers, "h100_not_observed")
    return len(drivers), sorted(set(drivers))


def _read_es_identity(cfg, context, auth):
    index = cfg["es_index"]
    try:
        with httpx.Client(base_url=cfg["es_url"], verify=context, auth=auth,
                          timeout=10, trust_env=False, follow_redirects=False) as client:
            cluster = client.get("/").raise_for_status().json()
            _require(type(cluster) is dict and cluster.get("cluster_uuid") == cfg["es_cluster_uuid"],
                     "es_cluster_mismatch")
            _require(str(cluster.get("version", {}).get("number", "")).startswith("7."),
                     "es7_required")
            response = client.get(f"/{index}/_settings/index.uuid",
                                  params={"flat_settings": "true"}).raise_for_status().json()
    except PreflightRefused:
        raise
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, AttributeError, RecursionError):
        raise PreflightRefused("strict_es_identity_read_failed") from None
    _require(type(response) is dict and set(response) == {index}
             and response[index] == {"settings": {"index.uuid": cfg["es_index_uuid"]}},
             "es_index_mismatch")


def _run(cfg, *, chat, prepare):
    _verify_checkout(cfg["revision"])
    h100_count, h100_drivers = _h100_inventory()
    try:
        es_context = ssl.create_default_context(cafile=str(cfg["es_ca_file"]))
        model_context = ssl.create_default_context(cafile=str(cfg["model_ca_file"]))
    except (OSError, ValueError):
        raise PreflightRefused("ca_file_unavailable") from None
    username = os.getenv("GLM_H100_ES_READ_USER")
    password = os.getenv("GLM_H100_ES_READ_PASSWORD")
    _require(username and password, "isolated_es_read_credentials_required")
    _read_es_identity(cfg, es_context, httpx.BasicAuth(username, password))
    try:
        key = read_ledger_key(cfg["key_file"])
        ledger = cfg["ledger_file"]
        _require(not prepare or not os.path.lexists(ledger), "fresh_private_ledger_required")
        counts = (QualityRuntimeStore(ledger, key, read_only=True).snapshot(include_rows=False)["counts"]
                  if ledger.exists() else None)
    except PreflightRefused:
        raise
    except (OSError, ValueError):
        raise PreflightRefused("private_ledger_unavailable") from None
    model = probe_model_endpoint(
        cfg["model_url"], os.getenv("GLM_H100_MODEL_BEARER"), cfg["model_name"],
        force_chat=chat, fallback_chat=False, catalog_timeout=10, chat_timeout=60,
        ssl_context=model_context,
    )
    model_ok = (model.inference is not None and model.eligible if chat else model.listed is True)
    if prepare and model_ok:
        try:
            store = QualityRuntimeStore(ledger, key, create=True)
            counts = store.snapshot(include_rows=False)["counts"]
        except (OSError, ValueError):
            raise PreflightRefused("private_ledger_unavailable") from None
    ready = model_ok and counts is not None
    return {
        "status": "preflight_pass" if ready else "review_required",
        "revision": cfg["revision"],
        "h100_local_count": h100_count,
        "h100_drivers": h100_drivers,
        "sqlite_version": sqlite3.sqlite_version,
        "es_identity": "strict_tls_pin_match",
        "catalog": {"reason": model.catalog.reason, "http_status": model.catalog.http_status,
                    "listed": model.listed},
        "completion": {"reason": model.inference.reason, "http_status": model.inference.http_status}
        if model.inference else {"reason": "not_run"},
        "ledger_counts": counts,
        "isolated_writeback_ack": "not_verified",
        "gpu_to_endpoint_binding": "not_verified",
        "manual_release_authority": "blocked",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", type=Path, help="operator-prepared isolated profile JSON")
    parser.add_argument("--prepare-ledger", action="store_true", help="create a new private local ledger")
    parser.add_argument("--chat", action="store_true", help="send one synthetic chat to the approved H100 endpoint")
    args = parser.parse_args(argv)
    try:
        cfg = _load_profile(args.profile)
        result = _run(cfg, chat=args.chat, prepare=args.prepare_ledger)
    except PreflightRefused as error:
        print(json.dumps({"status": "preflight_refused", "reason": str(error)}))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "preflight_pass" else 2


if __name__ == "__main__":
    raise SystemExit(main())
