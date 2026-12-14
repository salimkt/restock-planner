import io
from datetime import date

import numpy as np
import pandas as pd
import pytest
from openpyxl import Workbook

from app.engine import ingest
from app.engine.classify import abc_classes, demand_class, xyz_class
from app.engine.ingest import IngestError, detect_erp, parse_dates, parse_number


def csv_bytes(text: str) -> bytes:
    return text.strip().encode()


def test_parse_dates_formats_and_day_first_default():
    s = pd.Series(["05/04/2025", "2025-04-06", "20250407", "8-Apr-25", "09-04-2025", "10 Apr 2025", "junk"])
    out = parse_dates(s)
    assert [d.date() if not pd.isna(d) else None for d in out] == [
        date(2025, 4, 5),
        date(2025, 4, 6),
        date(2025, 4, 7),
        date(2025, 4, 8),
        date(2025, 4, 9),
        date(2025, 4, 10),
        None,
    ]


def test_parse_dates_month_first_when_column_proves_it():
    out = parse_dates(pd.Series(["04/13/2025", "04/05/2025"]))
    assert out.iloc[0].date() == date(2025, 4, 13)
    assert out.iloc[1].date() == date(2025, 4, 5)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("1,250.50", 1250.5), ("12 Box", 12.0), ("(5)", -5.0), ("-3", -3.0), (7, 7.0), ("4.5 kg", 4.5)],
)
def test_parse_number(raw, expected):
    assert parse_number(raw) == expected


@pytest.mark.parametrize("raw", ["", "abc", None, "nan"])
def test_parse_number_missing(raw):
    assert np.isnan(parse_number(raw))


@pytest.mark.parametrize(
    ("cols", "erp"),
    [
        (["Date", "Particulars", "Vch Type", "Stock Item", "Quantity"], "tally"),
        (["Bill Date", "Bill No", "Product", "Qty", "Rate"], "marg"),
        (["Date", "Party Name", "Item Name", "Quantity", "Price/Unit"], "vyapar"),
        (["date", "sku", "qty"], "canonical"),
    ],
)
def test_detect_erp(cols, erp):
    assert detect_erp(cols) == erp


TALLY = """
Demo Traders - Sales Register
Date,Particulars,Vch Type,Vch No.,Stock Item,Quantity,Rate,Value
01-04-2025,Shop A,Sales,1,Tea 250g,10 Pcs,100,1000
01-04-2025,Shop A,Sales,1,Tea 250g,10 Pcs,100,1000
02-04-2025,Shop B,Credit Note,2,Tea 250g,2 Pcs,100,200
03-04-2025,Shop C,Sales (Cancelled),3,Tea 250g,5,100,500
03-04-2025,Shop C,Receipt,4,Tea 250g,5,100,500
04-04-2025,Shop D,Sales,5,Sugar 1kg,4,45,180
bad,Shop E,Sales,6,Sugar 1kg,4,45,180
05-04-2025,Shop E,Sales,7,,4,45,180
"""


def test_read_sales_cleaning_rules():
    lines, q = ingest.read_sales(csv_bytes(TALLY), "register.csv")
    assert q["erp"] == "tally"
    assert q["dropped"] == {
        "cancelled": 1,
        "non_sales_voucher": 1,
        "blank_item": 1,
        "bad_date": 1,
        "bad_qty": 0,
        "duplicate": 1,
        "zero_qty": 0,
    }
    assert q["returns"] == 1
    tea = lines[lines["sku"] == "TEA 250G"]["qty"].tolist()
    assert tea == [10.0, -2.0]
    assert lines["revenue"].sum() == pytest.approx(1000 - 200 + 180)


def test_read_sales_drops_rows_on_or_after_as_of():
    lines, q = ingest.read_sales(csv_bytes(TALLY), "r.csv", as_of=date(2025, 4, 4))
    assert q["dropped"]["on_or_after_as_of"] == 1
    assert lines["date"].max() < pd.Timestamp(2025, 4, 4)


def test_marg_and_vyapar_layouts():
    marg = "Bill Date,Bill No,Product,Qty,Rate\n01/04/2025,1,Rice 10kg,3,600\n"
    lines, q = ingest.read_sales(csv_bytes(marg), "marg.csv")
    assert q["erp"] == "marg" and lines.iloc[0]["sku"] == "RICE 10KG"
    vy = (
        "Date,Party Name,Item Name,Quantity,Price/Unit,Transaction Type\n"
        "01/04/2025,X,Oil 1L,5,150,Sale\n02/04/2025,X,Oil 1L,1,150,Sale Return\n"
    )
    lines, q = ingest.read_sales(csv_bytes(vy), "vy.csv")
    assert q["erp"] == "vyapar" and lines["qty"].tolist() == [5.0, -1.0]


def test_xlsx_input():
    wb = Workbook()
    ws = wb.active
    ws.append(["date", "sku", "qty"])
    ws.append(["2025-04-01", "a-1", 3])
    ws.append(["2025-04-02", "a-1", 4])
    buf = io.BytesIO()
    wb.save(buf)
    lines, q = ingest.read_sales(buf.getvalue(), "sales.xlsx")
    assert q["erp"] == "canonical" and lines["qty"].sum() == 7


def test_errors():
    with pytest.raises(IngestError, match="no header"):
        ingest.read_sales(b"a,b,c\n1,2,3\n", "x.csv")
    with pytest.raises(IngestError, match="quantity"):
        ingest.read_sales(b"date,sku,price\n2025-01-01,a,3\n", "x.csv")
    with pytest.raises(IngestError, match="Unsupported"):
        ingest.read_sales(b"\x00\x01", "x.pdf")
    with pytest.raises(IngestError, match="No usable"):
        ingest.read_sales(b"date,sku,qty\nnope,a,3\n", "x.csv")


def test_row_limit(monkeypatch):
    monkeypatch.setattr(ingest, "MAX_ROWS", 2)
    with pytest.raises(IngestError, match="limit"):
        ingest.read_sales(b"date,sku,qty\n2025-01-01,a,1\n2025-01-02,a,1\n2025-01-03,a,1\n", "x.csv")


def test_item_master_joins_on_name_when_sales_have_no_codes():
    items = "Item Code,Stock Item,Supplier,Closing Stock,Case Pack\nT-1,Tea 250g,North,30,12\n"
    data = ingest.load(csv_bytes(TALLY), "r.csv", csv_bytes(items), "items.csv")
    assert data.quality["items_matched"] == 1
    assert data.quality["items_without_master"] == 1  # Sugar has no master row
    row = data.items.set_index("sku").loc["TEA 250G"]
    assert row["on_hand"] == 30 and row["case_pack"] == 12
    assert any("missing from the item master" in w for w in data.quality["warnings"])


def test_abc_classes():
    rev = np.array([50.0, 30.0, 10.0, 6.0, 4.0, 0.0])
    assert abc_classes(rev) == ["A", "A", "B", "B", "C", "C"]
    assert abc_classes(np.array([100.0])) == ["A"]
    assert abc_classes(np.zeros(3)) == ["C", "C", "C"]


def test_demand_and_xyz_classes():
    assert demand_class(np.full(20, 5.0)) == "smooth"
    assert demand_class(np.array([1, 30, 2, 25, 1, 40] * 4, dtype=float)) == "erratic"
    assert demand_class(np.array([0, 0, 5, 0, 0, 5, 0, 0, 6] * 3, dtype=float)) == "intermittent"
    assert demand_class(np.array([0, 0, 1, 0, 0, 40, 0, 0, 3] * 3, dtype=float)) == "lumpy"
    assert demand_class(np.zeros(5)) == "none"
    assert xyz_class(np.full(10, 3.0)) == "X"
    assert xyz_class(np.array([0, 10.0] * 5)) == "Z"
