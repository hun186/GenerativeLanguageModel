import threading, time, os, warnings
from czjLLM.job_manager.win_gui import try_start_gui, make_gui_sink
from czjLLM.utilities.processing_quality import quality_event_path
from czjLLM.job_manager.console_ui import setup_console_ui, add_log_sink
from ..utils.term_lock import TQDM_LOCK

def prepare_ui(ctx, total_rows: int):
    """建立 Win GUI（如可）+ Console 進度條，並回傳 GUI 句柄與還原函式。"""
    mode = os.environ.get("GLM_UI_MODE", "auto").strip().lower()
    if mode == "web":
        from czjLLM.job_manager.web_monitor import try_start_web_monitor
        gui = try_start_web_monitor(total_rows)
    elif mode in ("auto", "desktop"):
        gui = try_start_gui(total=total_rows, title="LLM 分析進度（Windows GUI）")
    else:
        gui = None
        if mode not in ("off", "central"):
            warnings.warn("Unsupported GLM_UI_MODE; processing continues without GUI",
                          RuntimeWarning)
    gui_sink = None
    if gui:
        gui_sink = make_gui_sink(gui)
        add_log_sink(gui_sink)
        ctx.gui_handle = gui
        ctx.gui_sink = gui_sink
        try:
            audit_path = getattr(ctx, "llm_call_audit_path", "") or ""
            gui.set_audit_path(audit_path)
            quality_path = quality_event_path(audit_path)
            gui.set_quality_event_path(str(quality_path) if quality_path else "")
        except Exception:
            pass

    ret = setup_console_ui(total_rows)

    # 同時支援回傳 3 或 4 值
    if len(ret) == 4:
        p_sched, p_done, restore_console, set_total = ret
    else:
        p_sched, p_done, restore_console = ret
        # 嘗試從 bar 物件上取得 set_total（若 setup_console_ui 有掛）
        set_total = getattr(p_sched, "set_total", None)

    #（可選）讓後續需要的人可用 ctx.set_total 呼叫
    ctx.set_total = set_total

    return gui, gui_sink, p_sched, p_done, restore_console


def prepare_ui_OLD(ctx, total_rows: int):
    """建立 Win GUI（如可）+ Console 進度條，並回傳 GUI 句柄與還原函式。"""
    gui = try_start_gui(total=total_rows, title="LLM 分析進度（Windows GUI）")
    gui_sink = None
    if gui:
        gui_sink = make_gui_sink(gui)
        add_log_sink(gui_sink)
        ctx.gui_handle = gui
        ctx.gui_sink = gui_sink

    p_sched, p_done, restore_console = setup_console_ui(total_rows)
    return gui, gui_sink, p_sched, p_done, restore_console

def start_bar_refresher(p_sched, p_done, interval=0.15):
    """定期 refresh 兩條 bar，搭配 TQDM_LOCK 避免被雜訊覆蓋。"""
    stop_ev = threading.Event()
    def _ref():
        while not stop_ev.is_set():
            try:
                with TQDM_LOCK:
                    p_sched.refresh()
                    p_done.refresh()
                #p_sched.refresh()
                #p_done.refresh()
            except Exception:
                pass
            time.sleep(interval)
    th = threading.Thread(target=_ref, daemon=True)
    th.start()
    return th, stop_ev