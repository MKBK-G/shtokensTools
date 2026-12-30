import json
import uuid
from decimal import Decimal
from itertools import islice
from pathlib import Path

from core import METRICS, SOURCES, reconcile
from sources import collect

HOME = Path(__file__).resolve().parent
CN = dict(
    upstream="上游",
    raw="原始",
    l3="三级",
    ops="运营",
    enterprise="企业",
    tokens="Token",
    cost="成本元",
    charge="收费元",
)


def dump(x):
    return json.dumps(x, ensure_ascii=False, default=str)


def build(tables, path, fixture=False):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    book = Workbook()
    book.remove(book.active)
    for title, rows in tables.items():
        sheet = book.create_sheet(title)
        for row in rows:
            sheet.append(row)
        # 文本始终按字面值保存，避免外部单元格被当作公式执行。
        for line in sheet:
            for cell in line:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
        if not fixture:
            sheet.freeze_panes = "A2"
            sheet.auto_filter.ref = sheet.dimensions
            for cell in sheet[1]:
                cell.fill = PatternFill("solid", fgColor="173958")
                cell.font = Font(bold=True, color="FFFFFF")
                sheet.column_dimensions[get_column_letter(cell.column)].width = (
                    65 if cell.value in ("原因", "核对结果") else 25
                )
    book.save(path)


def cell(x):
    if isinstance(x, Decimal):
        return float(x) if len(x.as_tuple().digits) <= 15 else str(x)
    return x


def summary(items, model):
    fields = [(s, k) for s in SOURCES for k in METRICS[s].split()]
    deltas = [
        (s, "ops" if k == "charge" else "upstream", k)
        for s, k in fields
        if s != "upstream" and (s, k) != ("ops", "charge")
    ]
    table = [
        ["公司", "Key ID"]
        + (["模型"] if model else [])
        + ["结论", "原因"]
        + [CN[s] + CN[k] for s, k in fields]
        + [CN[s] + "减" + CN[b] + CN[k] for s, b, k in deltas]
    ]
    for item in items:
        row = [
            *item["group"],
            "通过" if item["passed"] else "复核",
            "，".join(item["reasons"]),
        ]
        row.extend(cell(item["sources"].get(s, {}).get(k)) for s, k in fields)
        row.extend(cell(item["delta"].get(f"{s}-{b}.{k}")) for s, b, k in deltas)
        table.append(row)
    return table


def run(files, q, cfg, root, out):
    folder = out / uuid.uuid4().hex[:12]
    folder.mkdir(parents=True)
    trace = folder / "detail.jsonl"
    with trace.open("w", encoding="utf8") as f:
        result = reconcile(
            collect(files, q, cfg, root), q, cfg, lambda x: f.write(dump(x) + "\n")
        )
    detail = [
        [
            "来源",
            "定位",
            "公司",
            "Key ID",
            "模型",
            "时间",
            "Token",
            "成本元",
            "收费元",
            "单价",
            "原因",
        ]
    ]
    with trace.open(encoding="utf8") as f:
        for line in islice(f, 2000):
            x = json.loads(line)
            detail.append(
                [
                    CN[x["source"]],
                    x["ref"],
                    x["company"],
                    *[
                        x["fields"].get(k)
                        for k in (
                            "key",
                            "model",
                            "time",
                            "tokens",
                            "cost",
                            "charge",
                            "price",
                        )
                    ],
                    "，".join(x["errors"]),
                ]
            )
    status = "通过" if result["passed"] else "复核"
    overview = [
        ["核对项目", "核对结果"],
        ["总体结论", status],
        ["环境", q["environment"]],
        ["厂商", q["vendor"]],
        ["起始（含）", q["start"]],
        ["截止（不含）", q["end"]],
        ["未归属行", result["rejected"]],
        [
            "无纳入记录的来源",
            "、".join(CN[s] for s in result["missing_sources"]) or "无",
        ],
        ["模型异常组", sum(not i["passed"] for i in result["models"])],
        ["追溯", "明细展示前 2000 行，完整记录见 detail.jsonl"],
        ["口径", "成本对上游应付，企业收费对运营收费。空白表示不可比。"],
    ]
    overview.extend([CN[s] + "纳入行数", result["counts"].get(s, 0)] for s in SOURCES)
    for k in ("company", "level", "model", "apiKeyId"):
        if q.get(k):
            overview.append([k, q[k]])
    (folder / "result.json").write_text(dump(result), encoding="utf8")
    build(
        {
            "对账结论": overview,
            "公司与Key": summary(result["keys"], False),
            "模型核对": summary(result["models"], True),
            "明细追溯": detail,
        },
        folder / "report.xlsx",
    )
    return json.loads(
        dump(
            {
                **result,
                "keys": result["keys"][:20],
                "models": result["models"][:20],
                "key_count": len(result["keys"]),
                "model_count": len(result["models"]),
                "directory": str(folder),
            }
        )
    )
