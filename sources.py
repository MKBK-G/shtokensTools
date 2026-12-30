import base64
import csv
import hashlib
import io
import json
import os
import re
import zipfile
from datetime import timedelta
from urllib.request import HTTPRedirectHandler, Request, build_opener

from openpyxl import load_workbook

from core import DATES, NUM, SOURCES, interval

FIELDS = "time company vendor key model tokens cost charge".split()
HEAD = {
    "company": "企业名称 公司名称",
    "level": "企业层级 level",
    "vendor": "云厂商 厂商",
    "key": "KeyId APIKeyID",
    "model": "模型名称 模型",
    "time": "账单时间 调用时间 使用时间",
    "tokens": "Token用量 Token总量",
    "cost": "实际成本 成本金额",
    "charge": "收费金额 结算金额",
    "price": "优惠后单价 单价",
    "list_price": "刊例价",
    "original": "原价总费用 原价",
    "product": "产品名称",
    "subproduct": "子产品名称",
    "hour": "账单小时",
    "discounted": "折后价",
}
DEMO_HEADERS = {
    "vendor": "产品/产品信息",
    "model": "配置名称/产品信息",
    "key": "资源ID/资源信息",
    "tokens": "用量/用量信息",
    "price": "单价/价格信息",
    "original": "原价/原始费用金额",
    "discounted": "折后价/优惠&抵扣金额",
    "cost": "应付金额/应付&结算金额",
}


def norm(x):
    return re.sub(r"\s+", "", str(x)).casefold()


def mapping(headers, s, vendor, opt):
    aliases = {k: [k, *v.split()] for k, v in HEAD.items()}
    for k in NUM + DATES + ["call_status", "settlement_method"]:
        aliases.setdefault(k, [k])
    if s == "raw":
        aliases["cost"] += ["优惠后总价元", "优惠后总价(元)", "优惠后总价（元）"]
    if s == "upstream" and vendor == "DEMO_CLOUD":
        for k, v in DEMO_HEADERS.items():
            aliases[k] = [v, v.split("/")[0], "/".join(reversed(v.split("/")))]
    for k, v in opt.get("columns", {}).items():
        aliases[k] = [v]
    result = {}
    for k, names in aliases.items():
        for name in names:
            matches = [i for i, h in enumerate(headers) if norm(name) == norm(h)]
            if len(matches) > 1:
                raise ValueError("列名重复 " + k)
            if matches:
                result[k] = matches[0]
                break
        if k not in result:
            matches = [
                i
                for i, h in enumerate(headers)
                if norm(str(h).split("/")[-1]) in {norm(n) for n in names}
            ]
            if len(matches) > 1:
                raise ValueError("表头歧义")
            if matches:
                result[k] = matches[0]
    if len(set(result.values())) != len(result):
        raise ValueError("重复映射")
    return result


LIMIT = 64 * 1024**2


def local(item, root):
    if ("path" in item) == ("base64" in item):
        raise ValueError
    if "base64" in item:
        b = base64.b64decode(item["base64"], validate=True)
        if len(b) > LIMIT:
            raise ValueError
        return b, "upload.xlsx"
    if item["path"].startswith(("//", "\\\\")):
        raise ValueError
    p = (root / item["path"]).resolve()
    if (
        not p.is_relative_to(root)
        or p.suffix.lower() not in (".csv", ".xlsx")
        or p.stat().st_size > LIMIT
    ):
        raise ValueError
    return p.read_bytes(), p.name


def rows(b, name, s, vendor, opt, preview=False):
    wb = None
    try:
        if b.startswith(b"PK"):
            with zipfile.ZipFile(io.BytesIO(b)) as z:
                if sum(f.file_size for f in z.infolist()) > 512 * 1024**2:
                    raise ValueError
            wb = load_workbook(
                io.BytesIO(b), read_only=True, data_only=True, keep_links=False
            )
            ws = wb[opt["sheet"]] if opt.get("sheet") else wb.active
            name += "/" + ws.title
            it = ws.values
        else:
            if name.endswith(".xlsx"):
                raise ValueError
            it = csv.reader(io.StringIO(b.decode("utf-8-sig")))
        for _ in range(opt.get("skip", 0)):
            next(it)
        head = list(next(it))
        depth = opt.get("depth", 1)
        if depth not in (1, 2):
            raise ValueError("表头层数应为 1 或 2")
        if (
            "depth" not in opt
            and s == "upstream"
            and vendor == "DEMO_CLOUD"
            and any(
                str(x).strip() in ("产品信息", "用量信息", "价格信息", "应付&结算金额")
                for x in head
            )
        ):
            depth = 2
        if depth == 2:
            second = list(next(it))
            # 合并的父表头只在首列有值，按列向右补齐。
            last = ""
            for i, x in enumerate(head):
                last = x or last
                y = second[i] if i < len(second) else ""
                head[i] = "/".join(str(a).strip() for a in (last, y) if a)
        try:
            m = mapping(head, s, vendor, opt)
        except ValueError as exc:
            if not preview:
                raise
            yield dict(headers=head, depth=depth, error=str(exc), mapped={})
            return
        if preview:
            yield dict(
                headers=head,
                mapped={k: head[i] for k, i in m.items()},
                depth=depth,
                sheets=wb.sheetnames if wb else [],
            )
            return
        for i, line in enumerate(it, opt.get("skip", 0) + depth + 1):
            if any(x is not None and x != "" for x in line):
                yield (
                    s,
                    f"{name}#{i}",
                    {k: line[j] for k, j in m.items() if j < len(line)},
                )
    finally:
        if wb:
            wb.close()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def post(url, data, auth):
    req = Request(
        url,
        json.dumps(data).encode(),
        {"Authorization": auth, "Content-Type": "application/json"},
    )
    with build_opener(NoRedirect()).open(req, timeout=60) as res:
        b = res.read(LIMIT + 1)
        if len(b) > LIMIT:
            raise ValueError
        return b


def api(s, q, c, opt):
    start, end = interval(q)
    base = c["base"].rstrip("/")
    if not re.fullmatch(r"https://[\w.-]+(:\d+)?(/[\w.-]+)*", base):
        raise ValueError
    auth = os.environ["RECON_AUTH"]
    route = c["paths"][s]
    if not re.fullmatch(r"[\w/-]+", route):
        raise ValueError
    params = {"vendor": q["vendor"], **c.get("params", {}).get(s, {})}
    if s in ("ops", "enterprise"):
        params.update(start=q["start"], end=q["end"], limit=c.get("pageSize", 5000))
        for key in ("companyId", "modelId"):
            if q.get(key):
                params[key] = q[key]
        months = [None]
    else:
        months = []
        t = start.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        while t < end:
            months.append(t.strftime("%Y-%m"))
            t = (t + timedelta(days=32)).replace(day=1)
        if s == "l3":
            params.update(key=q.get("apiKeyId", ""), model=q.get("model", ""))
    for month in months:
        seen = set()
        for page in range(1, 10001):
            if month:
                params.update(month=month)
            else:
                params.update(page=page)
            b = post(base + "/" + route, params, auth)
            if not b.startswith(b"PK"):
                raise ValueError("导出非 XLSX")
            n = 0

            digest = hashlib.sha256()
            for row in rows(b, f"{s}-{month or page}.xlsx", s, q["vendor"], opt):
                digest.update(repr(row[2]).encode())
                n += 1
                yield row
            if month or n < params["limit"]:
                break
            if digest.digest() in seen:
                raise ValueError("重复分页")
            seen.add(digest.digest())
        else:
            raise ValueError("页数超限")


def mysql(q, c):
    import pymysql

    start, end = interval(q)
    db = c["database"]
    pattern = c["table"]
    size = int(c.get("batch", 2000))
    if not 0 < size <= 100000 or not re.fullmatch(r"\w+", db):
        raise ValueError
    columns = {k: c.get("columns", {}).get(k, k) for k in FIELDS}
    if any(not re.fullmatch(r"\w+", name) for name in columns.values()):
        raise ValueError
    select = ", ".join(f"`{col}` AS `{k}`" for k, col in columns.items())
    when = columns["time"]
    vendor = columns["vendor"]
    conn = pymysql.connect(
        host=os.environ["RECON_HOST"],
        user=os.environ["RECON_USER"],
        password=os.environ["RECON_PASSWORD"],
        port=int(c.get("port", 3306)),
        database=db,
        cursorclass=pymysql.cursors.SSDictCursor,
        read_timeout=120,
        connect_timeout=10,
    )
    try:
        with conn.cursor() as cur:
            cur.execute("START TRANSACTION READ ONLY")
            m = mapping(FIELDS, "ops", q["vendor"], {})
            while start < end:
                # ISO 周从周一零点切分，半开区间避免周界重复。
                stop = min(
                    end,
                    (start + timedelta(days=7 - start.weekday())).replace(
                        hour=0, minute=0, second=0, microsecond=0
                    ),
                )
                table = start.strftime(pattern)
                if not re.fullmatch(r"\w+", table):
                    raise ValueError
                sql = f"SELECT {select} FROM `{db}`.`{table}` WHERE `{when}` >= %s AND `{when}` < %s AND `{vendor}`=%s"
                cur.execute(sql, (start, stop, q["vendor"]))
                i = 0
                while batch := cur.fetchmany(size):
                    for obj in batch:
                        i += 1
                        yield (
                            "ops",
                            f"mysql/{table}/{start}#{i}",
                            {k: obj.get(FIELDS[j]) for k, j in m.items()},
                        )
                start = stop
    finally:
        conn.close()


def collect(files, q, cfg, root):
    env = cfg["environment"]
    if (
        q["environment"] != env
        or q["vendor"] not in cfg["vendors"]
        or "upstream" not in files
        or set(files) - set(SOURCES)
    ):
        raise ValueError
    used = set()
    if any(item["environment"] != env for item in files.values()):
        raise ValueError
    if any(q.get(k + "Id") and not q.get(k) for k in ("model", "company")):
        raise ValueError
    for mode in ("api", "mysql"):
        if mode in cfg and (
            cfg[mode]["environment"] != env or os.getenv("RECON_ENV") != env
        ):
            raise ValueError
    if "mysql" in cfg and "ops" in cfg.get("api", {}).get("sources", []):
        raise ValueError
    for s in SOURCES:
        opt = cfg.get("mapping", {}).get(s, {})
        if s == "upstream":
            opt = opt.get(q["vendor"], {})
        if s in files:
            item = files[s]
            b, name = local(item, root)

            h = hashlib.sha256(b).digest()
            if h in used:
                raise ValueError("重复文件")
            used.add(h)
            yield from rows(b, name, s, q["vendor"], opt)
        elif s in cfg.get("api", {}).get("sources", []):
            yield from api(s, q, cfg["api"], opt)
        elif s == "ops" and "mysql" in cfg:
            yield from mysql(q, cfg["mysql"])
