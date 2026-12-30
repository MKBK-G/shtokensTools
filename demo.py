import csv

from report import HOME, build, dump
from sources import DEMO_HEADERS

t = "2026-12-23 11:00:00"
q = dict(
    environment="demo",
    start="2026-12-23 00:00:00",
    end="2026-12-24 00:00:00",
    vendor="DEMO_CLOUD",
    company="示例甲",
    level="L3",
)


def generate(root):
    root.mkdir(exist_ok=True)
    cols = [*DEMO_HEADERS.values(), "账单时间/"]
    table = [[x.split("/")[i] for x in cols] for i in (1, 0)]
    files = {"upstream": dict(path="vendor.xlsx", environment="demo")}
    for i in range(2):
        table.append(["示例云", f"模型{i}", f"K0{i}", 2, 0.02, 0.08, 0.04, 0.04, t])
    build({"账单": table}, root / "vendor.xlsx", True)
    for s, header, data in [
        (
            "raw",
            "产品名称 子产品名称 账单小时 刊例价 优惠后单价 原价总费用 优惠后总价元",
            ["推理", "文本", 11, "0.04", "0.02", "0.08", "0.04"],
        ),
        ("l3", "实际成本", ["0.04"]),
        ("ops", "实际成本 结算金额", ["0.04", "0.09"]),
        ("enterprise", "收费金额", ["0.09"]),
    ]:
        files[s] = dict(path=s + ".csv", environment="demo")
        with (root / (s + ".csv")).open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(
                ("企业名称 云厂商 KeyId 模型名称 账单时间 Token用量 " + header).split()
            )
            for i in range(2):
                if i and s == "ops":
                    data[-1] = "1.20"
                w.writerow(
                    ["示例甲", "DEMO_CLOUD", f"K0{i}", f"模型{i}", t, 2000, *data]
                )
    (root / "request.json").write_text(
        dump(dict(files=files, query=q)), encoding="utf8"
    )


if __name__ == "__main__":
    generate(HOME / "examples")
