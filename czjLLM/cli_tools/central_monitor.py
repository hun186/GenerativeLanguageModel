"""Linux 中控臺一次設定、狀態與唯讀診斷。"""

import argparse
import json
import os
from pathlib import Path
import re
import sys

from czjLLM.job_manager.central_startup_status import (
    COMMAND, MODE_LABELS, observe, requested_mode, runtime_directory, select_runtime, summary,
)
from czjLLM.utilities.central_setup_file import KEYS, read_setup, write_setup
from czjLLM.utilities.env_overrides import (
    central_setup_state, czjllm_env_shadowed, czjllm_env_source, load_czjllm_env_files_once,
)


PROJECT = Path(__file__).resolve().parents[2]
_SOURCE_KEYS = KEYS | {"GLM_CENTRAL_LAN_PKI_DIR", "GLM_CENTRAL_OPERATOR_PKI_DIR",
                       "GLM_CENTRAL_HISTORY", "GLM_CENTRAL_HISTORY_DIR"}


class OperatorInputError(ValueError):
    """Fixed messages and validated setting names only."""


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    for name in ("status", "doctor"):
        action = commands.add_parser(name, help="檢查設定、Registry 與本機 listener")
        action.add_argument("--json", action="store_true", help="輸出機讀 JSON")
        action.add_argument("--redact-address", action="store_true", help="隱藏識別位址和埠")
        action.add_argument("--run-id", metavar="ID", help="查詢此 run 是否已登記")
    setup = commands.add_parser("setup", help="預覽一次性設定；只有 --apply 會寫檔")
    setup.add_argument("mode", choices=("local", "lan", "off"))
    setup.add_argument("--port", type=int)
    setup.add_argument("--topology", choices=("native", "bridge"))
    identity = setup.add_mutually_exclusive_group()
    identity.add_argument("--host", help="內網 IPv4 或 native auto")
    identity.add_argument("--host-file", help="管理員提供的主機識別檔")
    setup.add_argument("--bind", help="已核准的容器 bind")
    setup.add_argument("--confirm-port-mapping", action="store_true")
    setup.add_argument("--apply", action="store_true", help="核准寫入本機一次性設定")
    return root


def _setup_settings(args):
    values = {"GLM_UI_MODE": "auto" if args.mode == "off" else "central"}
    if args.mode != "lan" and any((args.topology, args.host, args.host_file, args.bind,
                                  args.confirm_port_mapping)):
        raise OperatorInputError("只有 LAN 模式接受網路拓撲設定。")
    if args.mode == "off":
        if args.port is not None:
            raise OperatorInputError("停用時無須指定連線埠。")
        return values
    port = 9010 if args.port is None else args.port
    if not 1 <= port <= 65535:
        raise OperatorInputError("連線埠須介於 1–65535。")
    values["GLM_WEB_PORT"] = str(port)
    values["GLM_WEB_REMOTE"] = "off" if args.mode == "local" else "lan"
    if args.mode == "local":
        return {**values, "GLM_WEB_HOST": "127.0.0.1"}
    if args.topology == "bridge":
        if not args.confirm_port_mapping or not args.bind or not (args.host or args.host_file) or args.host == "auto":
            raise OperatorInputError("Bridge 須明確指定主機識別及容器 bind，並確認已有核准的 port mapping。")
        values["GLM_WEB_BIND"] = args.bind
    elif args.topology != "native" or not args.host or args.bind or args.confirm_port_mapping:
        raise OperatorInputError("Native LAN 請指定已核准的介面 IPv4 或 --host auto。")
    if args.host_file:
        values["GLM_CENTRAL_LAN_HOST_FILE"] = args.host_file
    else:
        values["GLM_WEB_HOST"] = args.host
    return values


def setup(args, project):
    values = _setup_settings(args)
    existing = read_setup(project)
    overrides = {key: val for key, val in os.environ.items() if czjllm_env_source(key) != "setup"}
    conflict = sorted(key for key in values if key in overrides and values[key] != overrides[key])
    if conflict:
        raise OperatorInputError(f"較高優先序設定已覆寫 {', '.join(conflict)}。請先核對程序環境或 .env 設定。")
    effective = {**values, **overrides}
    if args.mode != "off":
        options = select_runtime(effective, runtime_directory())
        if options is None or options.problem or options.mode != args.mode:
            raise OperatorInputError("現有設定與預覽不相容。請先執行 doctor 檢查設定來源。")
        if args.mode == "lan":
            from czjLLM.cli_tools.central_lan_diagnostics import _local_bind

            config = options.transport
            if (config.host == "127.0.0.1" or not _local_bind(config.bind_host)
                    or (args.topology == "native" and config.bind_host != config.host)):
                raise OperatorInputError("LAN 位址未通過本機網路命名空間驗證。")
    label = MODE_LABELS["off" if args.mode == "off" else args.mode]
    if args.apply:
        write_setup(project, values, expected=existing)
        print(f"已儲存「{label}」。下次照原方式啟動 GLM。")
    else:
        print(f"預覽「{label}」。將寫入獨立的一次性設定檔，加入 --apply 才套用。")
    if args.topology == "bridge":
        print("繼續使用已核准的 host port mapping。請用 doctor 驗證容器內外連線。")


def inspect(args):
    mode = requested_mode(os.environ)
    active = mode in ("local", "lan", "mtls", "invalid_remote")
    if args.run_id is not None and not re.fullmatch(r"[0-9a-f]{32}", args.run_id):
        raise OperatorInputError("run ID 必須為 32 位小寫十六進位字元。")
    result = observe(select_runtime(os.environ, runtime_directory()) if active else None,
                     run_id=args.run_id, check_listener=args.command == "doctor")
    if not active:
        result["status"] = "disabled" if mode in ("console_auto", "off", "web", "desktop") else "invalid_configuration"
    result.update(schema=1, mode=mode, setup=central_setup_state(),
                  container_hint=("container_marker_present" if any(Path(p).exists()
                                  for p in ("/.dockerenv", "/run/.containerenv")) else "unknown"),
                  sources={key: czjllm_env_source(key) for key in sorted(_SOURCE_KEYS)},
                  overridden=sorted(key for key in _SOURCE_KEYS if czjllm_env_shadowed(key)),
                  next_steps={"setup": f"{COMMAND} setup local",
                              "doctor": f"{COMMAND} doctor",
                              "linux_port": "ss -ltn",
                              "windows_reachability": "Test-NetConnection <主機位址> -Port <連線埠>"})
    message = summary(result, hide_address=args.redact_address) if active else (
        f"可先預覽：{COMMAND} setup local")
    if args.redact_address:
        for key in ("host", "bind", "port", "url"):
            result.pop(key, None)
    if args.json:
        print(json.dumps(result, ensure_ascii=True))
    else:
        source = {"process": "程序環境", "setup": "一次性設定", "env": "環境設定檔",
                  "environment": "指定環境設定檔", "local": "本機覆寫", "default": "預設"}[result["sources"]["GLM_UI_MODE"]]
        print(f"模式：{MODE_LABELS[mode]}。設定來源：{source}。{message}")
        if result["setup"] == "invalid":
            print("一次性設定檔無法讀取。請核對擁有者和檔案權限。")
        if active:
            registry = {"observed": "已連線", "unavailable": "無法連線", "not_checked": "尚未檢查"}
            registration = {"confirmed": "已確認", "unconfirmed": "未確認", "not_requested": "未指定 run"}
            print(f"Registry：{registry[result['registry']]}。本次註冊：{registration[result['registration']]}。")
            print("Linux 埠：ss -ltn。Windows 請用 Test-NetConnection 檢查主機及埠。")
    return 0 if result["status"] in ("disabled", "listener_verified", "listener_reported") else 3


def main(argv=None):
    args = parser().parse_args(argv)
    if sys.platform != "linux":
        print("中央中控臺工具需要 Linux。", file=sys.stderr)
        return 2
    try:
        load_czjllm_env_files_once(base_dir=str(PROJECT))
        if args.command == "setup":
            setup(args, PROJECT)
            return 0
        return inspect(args)
    except OperatorInputError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (OSError, ValueError, RuntimeError):
        # Lower-level errors may contain private paths or arguments.
        print("中控臺設定或檢查無法完成。請用 --help 核對參數及本機設定檔權限。", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
