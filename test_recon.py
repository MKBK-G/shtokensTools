import asyncio
import base64
import json
import os
import sys
from datetime import datetime
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from openpyxl import load_workbook

from report import HOME, collect, reconcile
from sources import FIELDS, api, local, mysql, rows

ROOT = HOME / "examples"


@pytest.fixture(scope="session", autouse=True)
def synthesize(tmp_path_factory):
    global ROOT
    from demo import generate

    ROOT = tmp_path_factory.mktemp("synthetic")
    generate(ROOT)


ROUTES = {k: "exports/" + k for k in ("ops", "enterprise", "raw", "l3")}


def read(p):
    return json.loads(p.read_bytes())


def sample():
    args = read(ROOT / "request.json")
    c = read(HOME / "config.json")
    q = args["query"]
    return list(collect(args["files"], q, c, ROOT)), q, c


def calc(a, q, c):
    trace = []
    return reconcile(a, q, c, trace.append), trace


def test_base():
    a, q, c = sample()
    r, t = calc(a, q, c)
    assert len(t) == 10 and [x["passed"] for x in r["models"]] == [True, False]
    assert r["keys"][0]["sources"]["upstream"]["tokens"] == 2000
    assert r["models"][1]["delta"]["enterprise-ops.charge"] == Decimal("-1.11")
    assert "厂商低额但运营收费过高" in r["models"][1]["reasons"]
    q["model"] = "模型0"
    assert calc(a, q, c)[0]["passed"]
    q["end"] = "2026-12-23 11:00:00"
    assert not calc(a, q, c)[0]["passed"]


@pytest.mark.parametrize(
    "field",
    [
        "tokens",
        "price",
        "cost",
        "original",
        "discounted",
        "key",
        "model",
        "time",
        "vendor",
    ],
)
def test_missing(field):
    a, q, c = sample()
    del a[0][2][field]
    r, _ = calc(a, {**q, "model": "模型0"}, c)
    assert not r["passed"]
    if field == "cost":
        assert r["keys"][0]["sources"]["upstream"]["cost"] is None


def test_zero_price_rules():
    a, q, c = sample()
    q["model"] = "模型0"
    for _, _, v in a:
        if "cost" in v:
            v["cost"] = "0"
    assert calc(a, q, c)[0]["passed"]
    a[0][2]["price"] = "0.01"
    assert not calc(a, q, c)[0]["passed"]
    c["rules"]["price_ratio"] = "1"
    assert calc(a, q, c)[0]["passed"]
    a[0][2]["price"] = "NaN"
    assert not calc(a, q, c)[0]["passed"]


def test_ambiguity():
    a, q, c = sample()
    a.append(("ops", "other", {**a[6][2], "company": "另一家公司"}))
    r, t = calc(a, q, c)
    assert r["rejected"] == 1 and not r["passed"]
    assert (
        "upstream"
        not in next(x for x in r["keys"] if x["group"][1] == "K00")["sources"]
    )
    assert "公司归属歧义" in t[0]["errors"]
    assert not calc([], q, c)[0]["passed"]


def test_vendor():
    b = "名称,数量,实付\nM,10,0".encode()
    opt = {"columns": {"model": "名称", "tokens": "数量", "cost": "实付"}}
    assert next(rows(b, "vendor.csv", "upstream", "NEW", opt))[2] == dict(
        model="M", tokens="10", cost="0"
    )
    with pytest.raises(ValueError):
        local({"path": "../config.json"}, ROOT)
    args = read(ROOT / "request.json")
    args["files"]["ops"]["environment"] = "other"
    with pytest.raises(ValueError):
        list(collect(args["files"], args["query"], read(HOME / "config.json"), ROOT))


def test_http(monkeypatch):
    sent = []

    def post(url, p, auth):
        sent.append((url, p.copy()))
        return (ROOT / "vendor.xlsx").read_bytes()

    monkeypatch.setenv("RECON_AUTH", "mock")
    monkeypatch.setattr("sources.post", post)
    q = {
        **sample()[1],
        "end": "2027-01-02",
        "companyId": "C",
        "modelId": "M",
        "model": "模型0",
        "apiKeyId": "K00",
    }
    for s in ("ops", "enterprise", "raw", "l3"):
        list(api(s, q, dict(base="https://mock.invalid", paths=ROUTES), {}))
    assert len(sent) == 6 and sent[0][1]["end"] == q["end"]
    assert sent[1][1]["start"] == q["start"]
    assert sent[-1][1] == dict(
        vendor="DEMO_CLOUD",
        month="2027-01",
        key="K00",
        model="模型0",
    )
    with pytest.raises(ValueError, match="重复分页"):
        list(
            api(
                "ops",
                q,
                dict(base="https://mock.invalid", paths=ROUTES, pageSize=2),
                {},
            )
        )


def test_sql(monkeypatch):
    import pymysql

    for k in ["HOST", "USER", "PASSWORD"]:
        monkeypatch.setenv("RECON_" + k, "mock")
    connect = MagicMock()
    monkeypatch.setattr(pymysql, "connect", connect)
    cur = connect.return_value.cursor.return_value.__enter__.return_value
    cur.fetchmany.side_effect = [[dict.fromkeys(FIELDS, 1)], [], [{}], []]
    q = {**sample()[1], "end": "2026-12-29"}
    data = list(mysql(q, {"database": "demo", "table": "events_%G_%V", "batch": 1}))
    assert len(data) == 2 and len(data[0][2]) == len(FIELDS)
    readonly, a, b = cur.execute.call_args_list
    assert "READ ONLY" in readonly.args[0]
    assert "2026_52" in a.args[0] and "2026_53" in b.args[0]
    assert a.args[1][1] == b.args[1][0] == datetime(2026, 12, 28)
    assert "`time` < %s" in b.args[0]
    connect.return_value.close.assert_called_once()


def test_rollup_and_missing():
    a, q, c = sample()
    for _, _, v in a:
        v["key"] = "same"
    r, _ = calc(a, q, c)
    assert len(r["keys"]) == 1 and len(r["models"]) == 2
    assert r["keys"][0]["sources"]["ops"]["tokens"] == 4000
    assert not r["keys"][0]["passed"]
    r, _ = calc(a[:-2], q, c)
    assert not r["passed"] and r["missing_sources"] == ["enterprise"]


def test_date_hour():
    a, q, c = sample()
    q.update(start="2026-12-23 11:00:00", model="模型0")
    a[2][2]["time"] = "2026-12-23"
    assert calc(a, q, c)[0]["passed"]
    q["level"] = "L2"
    assert not calc(a, q, c)[0]["passed"]


def test_no_mixing(monkeypatch):
    req = read(ROOT / "request.json")
    cfg = read(HOME / "config.json")
    cfg["api"] = {"environment": "other", "sources": ["ops"]}
    monkeypatch.setenv("RECON_ENV", "demo")
    with pytest.raises(ValueError):
        list(collect(req["files"], req["query"], cfg, ROOT))
    del cfg["api"]
    req["files"]["ops"] = req["files"]["raw"]
    with pytest.raises(ValueError):
        list(collect(req["files"], req["query"], cfg, ROOT))


def test_volc_payable():
    a, q, c = sample()
    a[0][2]["discounted"] = "99.00"
    q["model"] = "模型0"
    assert calc(a, q, c)[0]["passed"]
    a[0][2]["cost"] = "0.051"
    assert not calc(a, q, c)[0]["passed"]


def test_mock_export_integration(monkeypatch, tmp_path):
    from report import build
    import csv

    with (ROOT / "ops.csv").open(encoding="utf-8-sig") as f:
        build({"流水": list(csv.reader(f))}, tmp_path / "mock.xlsx", True)
    req = read(ROOT / "request.json")
    del req["files"]["ops"]
    cfg = read(HOME / "config.json")
    cfg["api"] = dict(
        environment="demo", base="https://mock.invalid", paths=ROUTES, sources=["ops"]
    )
    monkeypatch.setenv("RECON_ENV", "demo")
    monkeypatch.setenv("RECON_AUTH", "mock")
    monkeypatch.setattr(
        "sources.post", lambda *args: (tmp_path / "mock.xlsx").read_bytes()
    )
    records = collect(req["files"], req["query"], cfg, ROOT)
    result, trace = calc(records, req["query"], cfg)
    assert [x["passed"] for x in result["models"]] == [True, False]
    assert any(row["ref"].startswith("ops-1.xlsx") for row in trace)


async def handshake(config):
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(HOME / "server.py")],
        env={"RECON_CONFIG": str(config), "PYTHONPATH": os.getenv("PYTHONPATH", "")},
    )
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as client:
            hello = await client.initialize()
            print("MCP", hello.protocolVersion)
            assert {t.name for t in (await client.list_tools()).tools} == {
                "read_skill",
                "preview",
                "reconcile",
            }
            resource = (await client.list_resources()).resources[0]
            assert "对账" in (await client.call_tool("read_skill", {})).content[0].text
            assert "对账" in (await client.read_resource(resource.uri)).contents[0].text
            args = read(ROOT / "request.json")
            upload = dict(
                environment="demo",
                base64=base64.b64encode((ROOT / "vendor.xlsx").read_bytes()).decode(),
            )
            args["files"]["upstream"] = upload
            preview = await client.call_tool(
                "preview", dict(file=upload, vendor="DEMO_CLOUD")
            )
            assert "应付金额" in preview.structuredContent["mapped"]["cost"]
            result = await client.call_tool("reconcile", args)
            assert not result.isError, result.content
            r = result.structuredContent
            assert [i["passed"] for i in r["models"]] == [True, False]
            folder = HOME / r["directory"]
            wb = load_workbook(folder / "report.xlsx", read_only=True)
            assert wb.sheetnames == ["对账结论", "公司与Key", "模型核对", "明细追溯"]
            assert wb.worksheets[2]["D2"].value == "通过"
            assert wb.worksheets[2]["D3"].value == "复核"
            wb.close()
            print(folder)


def test_stdio(tmp_path):
    cfg = read(HOME / "config.json")
    cfg.update(input=str(ROOT), output=str(tmp_path))
    p = tmp_path / "test.json"
    p.write_text(json.dumps(cfg), encoding="utf8")
    asyncio.run(handshake(p))


if __name__ == "__main__":
    asyncio.run(handshake(HOME / "config.json"))
