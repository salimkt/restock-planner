"""Excel and CSV exports of a plan. CSV cells are guarded against spreadsheet formula injection."""

from __future__ import annotations

import csv
import io
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from .plan import purchase_orders

PLAN_COLUMNS = [
    ("sku", "SKU"),
    ("item_name", "Item"),
    ("supplier", "Supplier"),
    ("status", "Status"),
    ("order_qty", "Order qty"),
    ("order_value", "Order value"),
    ("on_hand", "On hand"),
    ("on_order", "On order"),
    ("inventory_position", "Position"),
    ("reorder_point", "Reorder point"),
    ("order_up_to", "Order-up-to"),
    ("safety_stock", "Safety stock"),
    ("weekly_forecast", "Weekly forecast"),
    ("days_of_cover", "Days of cover"),
    ("lead_time_days", "Lead time (days)"),
    ("service_level", "Service level"),
    ("abc", "ABC"),
    ("xyz", "XYZ"),
    ("demand_class", "Demand class"),
    ("model", "Model"),
    ("holdout_wape", "Holdout WAPE"),
    ("naive_wape", "Naive WAPE"),
    ("last_sale", "Last sale"),
    ("reason", "Reason"),
]
DANGEROUS_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value: Any) -> Any:
    """Prefix text that a spreadsheet would treat as a formula (OWASP CSV injection)."""
    if isinstance(value, str) and value.startswith(DANGEROUS_PREFIXES):
        return "'" + value
    return value


def to_csv(lines: list[dict[str, Any]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow([label for _, label in PLAN_COLUMNS])
    for ln in lines:
        writer.writerow([safe_cell(ln.get(key)) if ln.get(key) is not None else "" for key, _ in PLAN_COLUMNS])
    return buf.getvalue().encode("utf-8-sig")


def to_xlsx(lines: list[dict[str, Any]], summary: dict[str, Any], settings: dict[str, Any], as_of: str) -> bytes:
    wb = Workbook()
    head = Font(bold=True, color="FFFFFF")
    fill = PatternFill("solid", fgColor="5A3A22")

    ws = wb.active
    assert ws is not None
    ws.title = "Plan"
    ws.append([label for _, label in PLAN_COLUMNS])
    for ln in lines:
        ws.append([safe_cell(ln.get(key)) for key, _ in PLAN_COLUMNS])
    _style(ws, head, fill)

    po = wb.create_sheet("Purchase orders")
    po.append(["Supplier", "SKU", "Item", "Order qty", "Unit cost", "Order value", "Status"])
    for group in purchase_orders(lines):
        for item in group["items"]:
            po.append(
                [
                    safe_cell(group["supplier"]),
                    safe_cell(item["sku"]),
                    safe_cell(item["item_name"]),
                    item["order_qty"],
                    item["unit_cost"],
                    item["order_value"],
                    item["status"],
                ]
            )
        po.append([f"Total {group['supplier']}", "", "", "", "", group["value"], ""])
    _style(po, head, fill)

    st = wb.create_sheet("Settings")
    st.append(["Key", "Value"])
    st.append(["as_of", as_of])
    for key, value in sorted(settings.items()):
        st.append([key, str(value)])
    for key, value in sorted(summary.items()):
        st.append([f"summary.{key}", str(value)])
    _style(st, head, fill)

    about = wb.create_sheet("About")
    about.append(
        [
            "Restock Planner: deterministic reorder plan. Every number comes from a formula; see the Reason "
            "column and docs/system-design.md section 5."
        ]
    )
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _style(ws: Any, head: Font, fill: PatternFill) -> None:
    for cell in ws[1]:
        cell.font = head
        cell.fill = fill
    ws.freeze_panes = "A2"
    for idx, column in enumerate(ws.iter_cols(min_row=1, max_row=min(ws.max_row, 200)), start=1):
        width = max((len(str(c.value)) for c in column if c.value is not None), default=8)
        ws.column_dimensions[get_column_letter(idx)].width = min(max(width + 2, 8), 60)
