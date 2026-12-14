"""Raw accounting-software exports -> clean canonical tables.

Accepted inputs
---------------
* A sales register (item-wise, one row per invoice line) exported as CSV or XLSX from Tally, Marg or
  Vyapar, or any file that uses the canonical columns ``date, sku, qty``. Column names differ between
  products; ``SALES_ALIASES`` maps them. Title rows above the header are skipped.
* An optional item master with supplier, cost, lead time, MOQ, case pack and stock position
  (``ITEM_ALIASES``).

Cleaning rules (each one is counted in the quality report)
---------------------------------------------------------
cancelled vouchers dropped; non-sales vouchers (purchase, receipt, payment, journal...) dropped; credit
notes and sales returns kept as negative quantities; exact duplicate rows dropped; rows with no item,
an unparseable date or an unparseable quantity dropped; zero quantities dropped; rows dated on or after
the as-of date dropped.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import numpy as np
import pandas as pd

MAX_ROWS = 300_000
MAX_SKUS = 5_000

SALES_ALIASES: dict[str, tuple[str, ...]] = {
    "date": (
        "date",
        "invoice_date",
        "bill_date",
        "voucher_date",
        "vch_date",
        "txn_date",
        "transaction_date",
        "inv_date",
        "doc_date",
    ),
    "sku": ("sku", "item_code", "product_code", "stock_item_code", "part_no", "part_number", "code", "item_id"),
    "item_name": (
        "item_name",
        "stock_item",
        "stock_item_name",
        "product",
        "product_name",
        "item",
        "item_description",
        "description",
    ),
    "qty": ("qty", "quantity", "billed_qty", "actual_qty", "billed_quantity", "sale_qty", "sold_qty"),
    "rate": ("rate", "unit_price", "price_unit", "price_per_unit", "sale_price", "price", "selling_price"),
    "amount": ("amount", "value", "net_amount", "line_amount", "taxable_value", "item_amount", "total", "gross_amount"),
    "voucher_type": ("voucher_type", "vch_type", "transaction_type", "txn_type", "document_type", "type"),
    "status": ("status", "is_cancelled", "cancelled"),
    "party": ("party", "party_name", "particulars", "customer", "customer_name", "buyer", "ledger"),
    "invoice_no": ("invoice_no", "voucher_no", "vch_no", "bill_no", "invoice_number", "voucher_number"),
}

ITEM_ALIASES: dict[str, tuple[str, ...]] = {
    "sku": ("sku", "item_code", "product_code", "stock_item_code", "part_no", "code", "item_id"),
    "item_name": ("item_name", "stock_item", "stock_item_name", "product", "product_name", "item", "name"),
    "supplier": ("supplier", "vendor", "supplier_name", "preferred_supplier", "vendor_name"),
    "unit_cost": ("unit_cost", "cost", "cost_price", "purchase_rate", "purchase_price", "landed_cost"),
    "lead_time_days": ("lead_time_days", "lead_time", "lt_days", "lead_days"),
    "lead_time_sd_days": ("lead_time_sd_days", "lead_time_sd", "lt_sd", "lead_time_std"),
    "moq": ("moq", "min_order_qty", "minimum_order_qty", "min_order"),
    "case_pack": ("case_pack", "pack_size", "case_qty", "carton_qty", "pack", "multiple"),
    "on_hand": ("on_hand", "closing_qty", "closing_stock", "stock", "qty_on_hand", "closing_balance", "current_stock"),
    "on_order": ("on_order", "open_po_qty", "pending_po", "on_order_qty", "po_pending"),
    "backorders": ("backorders", "backorder", "back_order", "pending_sales_orders"),
}

CANCEL_WORDS = ("cancel", "void", "deleted")
RETURN_WORDS = ("credit note", "credit_note", "cr note", "return", "sales return")
SALE_WORDS = ("sale", "sales", "invoice", "tax invoice", "bill", "pos")
TRUTHY = {"1", "true", "yes", "y", "cancelled", "canceled", "void"}


class IngestError(ValueError):
    """Raised when a file cannot be turned into usable sales data."""


@dataclass
class SalesData:
    lines: pd.DataFrame  # date, sku, item_name, qty, revenue
    items: pd.DataFrame  # sku, item_name, supplier, unit_cost, lead_time_days, ... (may be empty)
    erp: str
    quality: dict[str, Any] = field(default_factory=dict)

    @property
    def last_date(self) -> date:
        last: date = pd.Timestamp(self.lines["date"].max()).date()
        return last


# --------------------------------------------------------------------------- helpers
def norm_col(name: Any) -> str:
    return re.sub(r"[^0-9a-zA-Z]+", "_", str(name).strip()).strip("_").lower()


def sku_key(name: Any) -> str:
    return re.sub(r"\s+", " ", str(name).strip()).upper()


def detect_erp(columns: list[str]) -> str:
    cols = {norm_col(c) for c in columns}
    if "stock_item" in cols and ("particulars" in cols or "gstin_uin" in cols or "vch_type" in cols):
        return "tally"
    if "product" in cols and ("bill_date" in cols or "bill_no" in cols):
        return "marg"
    if "party_name" in cols and "item_name" in cols and ("price_unit" in cols or "transaction_type" in cols):
        return "vyapar"
    return "canonical"


def _find(cols: list[str], aliases: tuple[str, ...]) -> str | None:
    for alias in aliases:
        if alias in cols:
            return alias
    return None


def _read_table(raw: bytes, filename: str, aliases: dict[str, tuple[str, ...]]) -> pd.DataFrame:
    """Read CSV/XLSX as text, find the header row (title rows are common in Tally exports)."""
    name = filename.lower()
    try:
        if name.endswith((".xlsx", ".xlsm")):
            grid = pd.read_excel(io.BytesIO(raw), header=None, dtype=str, engine="openpyxl")
        elif name.endswith((".csv", ".txt", ".tsv")) or not name:
            text = _decode(raw)
            sep = "\t" if name.endswith(".tsv") or text[:2000].count("\t") > text[:2000].count(",") else ","
            # csv.reader keeps ragged rows (title rows have fewer fields than the header and body).
            rows = [r for r in csv.reader(io.StringIO(text), delimiter=sep) if any(c.strip() for c in r)]
            width = max((len(r) for r in rows), default=0)
            grid = pd.DataFrame([r + [None] * (width - len(r)) for r in rows], dtype=object)
        else:
            raise IngestError(f"Unsupported file type: {filename}. Use CSV or XLSX.")
    except IngestError:
        raise
    except Exception as exc:  # pandas raises many types for malformed files
        raise IngestError(f"Could not read {filename}: {exc}") from exc
    if grid.empty:
        raise IngestError(f"{filename} is empty.")
    known = {a for group in aliases.values() for a in group}
    header_idx = 0
    best = -1
    for i in range(min(15, len(grid))):
        hits = sum(1 for v in grid.iloc[i].tolist() if norm_col(v) in known)
        if hits > best:
            best, header_idx = hits, i
    if best < 2:
        raise IngestError(f"{filename}: no header row with recognised columns (need at least date/item/qty).")
    cols = [norm_col(v) or f"col_{j}" for j, v in enumerate(grid.iloc[header_idx].tolist())]
    body = grid.iloc[header_idx + 1 :].reset_index(drop=True)
    body.columns = _dedupe(cols)
    body = body.dropna(how="all")
    return body


def _dedupe(cols: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    out = []
    for c in cols:
        if c in seen:
            seen[c] += 1
            out.append(f"{c}_{seen[c]}")
        else:
            seen[c] = 0
            out.append(c)
    return out


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise IngestError("Could not decode the file text.")  # pragma: no cover - latin-1 never fails


NUM_RE = re.compile(r"[-+]?\d*\.?\d+")


def parse_number(value: Any) -> float:
    """'1,250.50' -> 1250.5; '12 Box' -> 12; '(5)' -> -5; '' -> nan."""
    if value is None:
        return float("nan")
    if isinstance(value, int | float | np.integer | np.floating):
        return float(value)
    s = str(value).strip().replace(",", "")
    if not s or s.lower() in {"nan", "none", "-"}:
        return float("nan")
    negative = s.startswith("(") and s.endswith(")")
    m = NUM_RE.search(s)
    if not m:
        return float("nan")
    num = float(m.group(0))
    return -abs(num) if negative else num


def parse_dates(values: pd.Series) -> pd.Series:
    """Parse ISO, dd-mm-yyyy, dd/mm/yyyy, d-Mon-yy and Tally yyyymmdd dates.

    Slash/dash numeric dates are read day-first (Indian convention) unless the column proves it is
    month-first: some value has a second part above 12 while no value has a first part above 12.
    """
    text = values.astype(str).str.strip()
    out = pd.Series(pd.NaT, index=values.index, dtype="datetime64[ns]")

    compact = text.str.fullmatch(r"\d{8}")
    if compact.any():
        out[compact] = pd.to_datetime(text[compact], format="%Y%m%d", errors="coerce")

    iso = text.str.match(r"^\d{4}-\d{1,2}-\d{1,2}")
    if iso.any():
        out[iso] = pd.to_datetime(text[iso].str.slice(0, 10), format="%Y-%m-%d", errors="coerce")

    mon = text.str.fullmatch(r"\d{1,2}[-/ ][A-Za-z]{3,9}[-/ ]\d{2,4}")
    if mon.any():
        cleaned = text[mon].str.replace(r"[/ ]", "-", regex=True)
        parsed = pd.to_datetime(cleaned, format="%d-%b-%Y", errors="coerce")
        short = parsed.isna()
        if short.any():
            parsed[short] = pd.to_datetime(cleaned[short], format="%d-%b-%y", errors="coerce")
        still = parsed.isna()
        if still.any():
            parsed[still] = pd.to_datetime(cleaned[still], format="%d-%B-%Y", errors="coerce")
        out[mon] = parsed

    numeric = text.str.fullmatch(r"\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}")
    if numeric.any():
        parts = text[numeric].str.split(r"[-/.]", regex=True, expand=True)
        first = parts[0].astype(int)
        second = parts[1].astype(int)
        year = parts[2].astype(int)
        year = year.where(year >= 100, year + 2000)
        month_first = bool((second > 12).any() and not (first > 12).any())
        day, month = (second, first) if month_first else (first, second)
        frame = pd.DataFrame({"year": year, "month": month, "day": day})
        out[numeric] = pd.to_datetime(frame, errors="coerce")
    return out


def _voucher_kind(value: Any) -> str:
    s = str(value).strip().lower()
    if not s or s == "nan":
        return "sale"
    if any(w in s for w in CANCEL_WORDS):
        return "cancelled"
    if any(w in s for w in RETURN_WORDS):
        return "return"
    if any(w in s for w in SALE_WORDS):
        return "sale"
    return "other"


# --------------------------------------------------------------------------- public API
def read_sales(raw: bytes, filename: str, as_of: date | None = None) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Return canonical sales lines (date, sku, item_name, qty, revenue) and quality counters."""
    table = _read_table(raw, filename, SALES_ALIASES)
    cols = list(table.columns)
    erp = detect_erp(cols)
    pick = {role: _find(cols, aliases) for role, aliases in SALES_ALIASES.items()}
    if pick["date"] is None:
        raise IngestError("Sales file has no date column.")
    if pick["qty"] is None:
        raise IngestError("Sales file has no quantity column.")
    if pick["sku"] is None and pick["item_name"] is None:
        raise IngestError("Sales file has no item or SKU column.")

    q: dict[str, Any] = {"erp": erp, "rows_in": len(table)}
    if len(table) > MAX_ROWS:
        raise IngestError(f"Sales file has {len(table):,} rows; the limit is {MAX_ROWS:,}.")

    df = pd.DataFrame(index=table.index)
    df["date"] = parse_dates(table[pick["date"]])
    name_col = pick["item_name"] or pick["sku"]
    sku_col = pick["sku"] or pick["item_name"]
    assert name_col is not None and sku_col is not None
    df["item_name"] = table[name_col].astype(str).str.strip()
    df["sku"] = table[sku_col].map(lambda v: "" if pd.isna(v) else sku_key(v))
    df["qty"] = table[pick["qty"]].map(parse_number)
    rate = table[pick["rate"]].map(parse_number) if pick["rate"] else pd.Series(np.nan, index=table.index)
    amount = table[pick["amount"]].map(parse_number) if pick["amount"] else pd.Series(np.nan, index=table.index)

    kinds = (
        table[pick["voucher_type"]].map(_voucher_kind) if pick["voucher_type"] else pd.Series("sale", index=table.index)
    )
    if pick["status"]:
        cancelled_flag = table[pick["status"]].astype(str).str.strip().str.lower().isin(TRUTHY)
        kinds = kinds.where(~cancelled_flag, "cancelled")

    dropped: dict[str, int] = {}
    keep = pd.Series(True, index=table.index)

    def drop(mask: pd.Series, reason: str) -> None:
        nonlocal keep
        hit = mask & keep
        dropped[reason] = int(hit.sum())
        keep = keep & ~mask

    drop(kinds.eq("cancelled"), "cancelled")
    drop(kinds.eq("other"), "non_sales_voucher")
    drop(df["sku"].isin(["", "NAN", "NONE"]), "blank_item")
    drop(df["date"].isna(), "bad_date")
    drop(df["qty"].isna(), "bad_qty")
    dup = table.duplicated(keep="first")
    drop(dup, "duplicate")

    returns = kinds.eq("return") & keep
    df.loc[returns, "qty"] = -df.loc[returns, "qty"].abs()
    amount = amount.where(~returns, -amount.abs())
    drop(df["qty"].eq(0), "zero_qty")

    if as_of is not None:
        drop(df["date"] >= pd.Timestamp(as_of), "on_or_after_as_of")

    revenue = amount.where(amount.notna(), df["qty"] * rate)
    df["revenue"] = revenue.where(revenue.notna(), df["qty"])
    out = df[keep].copy()
    out["date"] = out["date"].dt.normalize()
    out = out.sort_values(["date", "sku"], kind="stable").reset_index(drop=True)

    if out.empty:
        raise IngestError("No usable sales rows after cleaning. Check the date, item and quantity columns.")
    names = out.groupby("sku", sort=True)["item_name"].agg(lambda s: s.mode().iloc[0])
    out["item_name"] = out["sku"].map(names)
    sku_count = int(out["sku"].nunique())
    if sku_count > MAX_SKUS:
        raise IngestError(f"Sales file has {sku_count:,} items; the limit is {MAX_SKUS:,}.")

    q.update(
        {
            "rows_used": len(out),
            "dropped": dropped,
            "returns": int(returns.sum()),
            "sku_count": sku_count,
            "date_from": out["date"].min().date().isoformat(),
            "date_to": out["date"].max().date().isoformat(),
            "has_revenue": bool(pick["amount"] or pick["rate"]),
            "sku_from": "code" if pick["sku"] else "name",
            "columns": {k: v for k, v in pick.items() if v},
        }
    )
    return out[["date", "sku", "item_name", "qty", "revenue"]], q


ITEM_NUMERIC = (
    "unit_cost",
    "lead_time_days",
    "lead_time_sd_days",
    "moq",
    "case_pack",
    "on_hand",
    "on_order",
    "backorders",
)


def read_items(raw: bytes, filename: str) -> tuple[pd.DataFrame, dict[str, Any]]:
    table = _read_table(raw, filename, ITEM_ALIASES)
    cols = list(table.columns)
    pick = {role: _find(cols, aliases) for role, aliases in ITEM_ALIASES.items()}
    key_col = pick["sku"] or pick["item_name"]
    if key_col is None:
        raise IngestError("Item master has no SKU or item name column.")
    df = pd.DataFrame(index=table.index)
    df["sku"] = table[key_col].map(lambda v: "" if pd.isna(v) else sku_key(v))
    name_col = pick["item_name"] or key_col
    df["item_name"] = table[name_col].astype(str).str.strip()
    df["supplier"] = table[pick["supplier"]].fillna("").astype(str).str.strip() if pick["supplier"] else ""
    for col in ITEM_NUMERIC:
        df[col] = table[pick[col]].map(parse_number) if pick[col] else np.nan
    df = df[~df["sku"].isin(["", "NAN", "NONE"])]
    before = len(df)
    df = df.drop_duplicates("sku", keep="last").sort_values("sku", kind="stable").reset_index(drop=True)
    q = {
        "rows_in": len(table),
        "items": len(df),
        "duplicate_skus": before - len(df),
        "columns": {k: v for k, v in pick.items() if v},
    }
    return df, q


def empty_items() -> pd.DataFrame:
    frame = pd.DataFrame(
        {"sku": pd.Series(dtype=str), "item_name": pd.Series(dtype=str), "supplier": pd.Series(dtype=str)}
    )
    for col in ITEM_NUMERIC:
        frame[col] = pd.Series(dtype=float)
    return frame


def load(
    sales_raw: bytes, sales_name: str, items_raw: bytes | None = None, items_name: str = "", as_of: date | None = None
) -> SalesData:
    lines, q = read_sales(sales_raw, sales_name, as_of=as_of)
    if items_raw:
        items, iq = read_items(items_raw, items_name or "items.csv")
        if q["sku_from"] == "name":
            # The sales register identifies items by name only, so join the master on name too.
            items["sku"] = items["item_name"].map(sku_key)
            items = items.drop_duplicates("sku", keep="last").sort_values("sku", kind="stable")
            items = items.reset_index(drop=True)
            iq["joined_on"] = "item_name"
        q["item_master"] = iq
        sold = set(lines["sku"].unique())
        mastered = set(items["sku"])
        q["items_matched"] = len(sold & mastered)
        q["items_without_master"] = len(sold - mastered)
        q["master_items_without_sales"] = len(mastered - sold)
    else:
        items = empty_items()
        q["items_matched"] = 0
        q["items_without_master"] = int(lines["sku"].nunique())
    warnings = []
    if not items_raw:
        warnings.append("No item master: stock on hand is taken as 0 and default lead times are used.")
    elif q["items_without_master"]:
        warnings.append(
            f"{q['items_without_master']} sold items are missing from the item master; defaults are used for them."
        )
    if not q["has_revenue"]:
        warnings.append("No rate or amount column: ABC classes use quantity instead of revenue.")
    q["warnings"] = warnings
    return SalesData(lines=lines, items=items, erp=q["erp"], quality=q)
