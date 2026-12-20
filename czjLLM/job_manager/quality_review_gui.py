"""Managed ES review within the existing GLM Tk process."""
from datetime import datetime, timezone


_PHASES = {
    "NEEDS_REVIEW": "待人工審查",
    "WRITE_UNCERTAIN": "寫回不確定",
    "ACTIVE": "未結算",
    "IN_FLIGHT": "未結算",
    "UNCERTAIN": "未結算",
    "READY": "可修復",
    "UNASSESSED": "未評估",
    "COMPLETE": "已完成",
}
_REASONS = {
    "PROFILE_REJECTED": "輸出不符合 MultiDim Event 結構規則",
    "REQUIRED_OUTPUT_REJECTED": "必要輸出欄位未通過驗證",
    "SCHEMA_TIME_PRECISION": "日期格式與時間精度不一致",
    "SCHEMA_MISSING_FIELD": "MultiDim Event 缺少結構必填欄位",
    "SCHEMA_EVENT_REFERENCE": "事件參照不符合結構規則",
}


def quality_review_summary(snapshot):
    if not snapshot or snapshot.get("unavailable"):
        return "品質審查暫不可用"
    counts = snapshot["counts"]
    return f"品質失敗 {counts['failures']}｜待審查 {counts['review']}｜寫回不確定 {counts['send_uncertain']}"


def filter_quality_rows(snapshot, query, phase):
    if not snapshot or snapshot.get("unavailable"):
        return []
    needle = query.strip().casefold()
    return [row for row in snapshot["rows"]
            if (phase == "全部" or _PHASES[row["phase"]] == phase)
            and (not needle or needle in row["id"].casefold()
                 or needle in (row["failure"] or "").casefold()
                 or needle in (row.get("detail") or "").casefold()
                 or needle in _REASONS.get(row.get("detail") or row["failure"], "").casefold())]


class ManagedQualityReview:
    def __init__(self, parent, snapshot):
        import tkinter as tk
        from tkinter import ttk

        self.snapshot = snapshot
        self.window = tk.Toplevel(parent)
        self.window.title("GLM ES 品質審查")
        self.window.geometry("820x490")
        self.summary = ttk.Label(self.window, padding=8)
        self.summary.pack(fill="x")
        filters = ttk.Frame(self.window, padding=(8, 0))
        filters.pack(fill="x")
        ttk.Label(filters, text="搜尋匿名識別碼或原因").pack(side="left")
        self.query = tk.StringVar()
        ttk.Entry(filters, textvariable=self.query).pack(side="left", fill="x", expand=True, padx=6)
        self.phase = ttk.Combobox(filters, state="readonly",
                                  values=("全部", *dict.fromkeys(_PHASES.values())), width=14)
        self.phase.set("全部")
        self.phase.pack(side="left")
        self.phase.bind("<<ComboboxSelected>>", self._render)
        table = ttk.Frame(self.window, padding=8)
        table.pack(fill="both", expand=True)
        self.list = ttk.Treeview(table, columns=("id", "phase", "remaining", "reason"),
                                show="headings", selectmode="browse")
        for column, label, width in (("id", "匿名識別碼", 180), ("phase", "狀態", 104),
                                     ("remaining", "剩餘次數", 72), ("reason", "異常原因", 310)):
            self.list.heading(column, text=label)
            self.list.column(column, width=width, anchor="w")
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.list.yview)
        self.list.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.list.pack(side="left", fill="both", expand=True)
        self.details = tk.Text(self.window, height=7, wrap="word", state="disabled")
        self.details.pack(fill="x", padx=8)
        self.list.bind("<<TreeviewSelect>>", self._detail)
        self.query.trace_add("write", self._render)
        bottom = ttk.Frame(self.window, padding=8)
        bottom.pack(fill="x")
        ttk.Button(bottom, text="人工解除", state="disabled").pack(side="left")
        ttk.Label(bottom, text="尚未設定可驗證的操作員身分與解除權限。").pack(side="left", padx=8)
        self._render()

    def update(self, snapshot):
        if snapshot != self.snapshot:
            self.snapshot = snapshot
            self._render()

    def _render(self, *_):
        selected = self.list.selection()
        self.list.delete(*self.list.get_children())
        self.rows = {row["id"]: row for row in filter_quality_rows(self.snapshot, self.query.get(), self.phase.get())}
        for row in self.rows.values():
            self.list.insert("", "end", iid=row["id"], values=(
                row["id"][:16], _PHASES[row["phase"]], row["remaining"],
                _REASONS.get(row.get("detail"), _REASONS.get(row["failure"], row["failure"])) or "—"))
        summary = quality_review_summary(self.snapshot)
        if self.snapshot and self.snapshot.get("truncated"):
            summary += "｜清單已截出前 2,000 筆"
        self.summary.configure(text=summary)
        if selected and selected[0] in self.rows:
            self.list.selection_set(selected[0])
        self._detail()

    def _detail(self, *_):
        selected = self.list.selection()
        row = self.rows.get(selected[0]) if selected else None
        lines = []
        if row:
            lines.append(row["id"])
            if row["failure"]:
                lines.append(f"{row['failure']}  {_REASONS.get(row['failure'], '')}")
            if row.get("detail"):
                lines.append(f"{row['detail']}  {_REASONS.get(row['detail'], '')}")
            lines.extend(f"{datetime.fromtimestamp(event['at'], timezone.utc):%Y-%m-%d %H:%M:%S} UTC"
                         f"  {event['code']}  修訂 {event['revision']}" for event in row["history"])
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        self.details.insert("1.0", "\n".join(lines))
        self.details.configure(state="disabled")
