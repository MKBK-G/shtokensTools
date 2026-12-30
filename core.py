"""只处理标准字段。调用方负责提供同一环境的记录迭代器。"""

import json
from collections import defaultdict
from datetime import datetime
from decimal import Decimal as D
from decimal import InvalidOperation, localcontext
from tempfile import TemporaryFile

SOURCES = ("upstream", "raw", "l3", "ops", "enterprise")
METRICS = {
    "upstream": "tokens cost",
    "raw": "tokens cost",
    "l3": "tokens cost",
    "ops": "tokens cost charge",
    "enterprise": "tokens charge",
}
DEFAULTS = dict(amount="0.01", tokens="0", low="0.1", high="1", price_ratio="0.2")
EXTRA = ["input_tokens", "output_tokens"]
DATES = ["time"]
NUM = EXTRA + "tokens cost charge price list_price original discounted hour".split()
REQUIRED = dict(
    upstream="price",
    raw="price list_price original product subproduct hour",
    ops="company",
    enterprise="company",
    l3="",
)


def number(v):
    if v is None or v == "":
        return None
    try:
        x = D(str(v))
        if x.is_finite() and abs(x.adjusted()) <= 30 and len(x.as_tuple().digits) <= 38:
            return x
    except InvalidOperation:
        pass
    return None


def interval(q):
    start, end = (datetime.fromisoformat(q[k]) for k in ("start", "end"))
    if start >= end or start.tzinfo or end.tzinfo or not q.get("vendor"):
        raise ValueError("时间或厂商无效")
    return start, end


def reconcile(records, q, config, trace):
    with localcontext() as ctx:
        # 全程十进制，比较前不按分舍入，输出 JSON 以字符串保留精度。
        ctx.prec = 100
        with TemporaryFile(mode="w+t", encoding="utf8") as spool:
            return _run(records, q, config, trace, spool)


def _run(records, q, cfg, trace, spool):
    start, end = interval(q)
    rules = {**DEFAULTS, **cfg.get("rules", {})}
    if rules.keys() != DEFAULTS.keys() or any(
        number(x) is None or number(x) < 0 for x in rules.values()
    ):
        raise ValueError("规则无效")
    r = {k: number(v) for k, v in rules.items()}
    owners = defaultdict(set)
    for key, company in cfg.get("owners", {}).items():
        owners[key].add(company)
    groups = defaultdict(dict)
    issues = defaultdict(set)
    rejected = 0
    counts = defaultdict(int)
    for source, ref, row in records:
        v = {
            k: str(x).strip()
            for k, x in row.items()
            if x is not None and str(x).strip()
        }
        for key in ("vendor", "model", "key", "company"):
            if key in v:
                v[key] = cfg.get("aliases", {}).get(key, {}).get(v[key], v[key])
        if v.get("vendor", q["vendor"]) != q["vendor"]:
            continue
        if any(
            v.get(k) != value
            for k, value in cfg.get("filters", {}).get(source, {}).items()
        ):
            continue
        if q.get("apiKeyId") and v.get("key", q["apiKeyId"]) != q["apiKeyId"]:
            continue
        errors = []
        # 仅日期的原始账单需拼接独立小时列，避免全部落在午夜。
        if (
            source == "raw"
            and len(v.get("time", "")) == 10
            and v.get("hour", "").isdigit()
        ):
            v["time"] += " " + v["hour"].zfill(2) + ":00:00"
        for k in DATES:
            if k in v:
                try:
                    t = datetime.fromisoformat(v[k])
                    if t.tzinfo:
                        raise ValueError
                    if k == "time" and not start <= t < end:
                        break
                except ValueError:
                    errors.append(k + " 无效")
        else:
            required = set(
                (
                    "key model vendor time " + METRICS[source] + " " + REQUIRED[source]
                ).split()
            )
            required.update(cfg.get("required", {}).get(source, []))
            if source in cfg.get("prescoped", []):
                required.discard("time")
            if source in cfg.get("fixed_vendor", []):
                v.setdefault("vendor", q["vendor"])
            for k in sorted(required):
                if k not in v:
                    errors.append("缺少 " + k)
            for k in NUM:
                if k not in v:
                    continue
                x = number(v[k])
                if (
                    x is None
                    or x < 0
                    or (k == "hour" and (x > 23 or x % 1))
                    or (k.endswith(("_tokens", "_count")) and x % 1)
                ):
                    errors.append(k + " 数值异常")
                    v.pop(k)
            if "tokens" in v:
                # 示例用量按千 Token，还原为整数后再与平台比较。
                unit = (
                    1000 if source == "upstream" and q["vendor"] == "DEMO_CLOUD" else 1
                )
                unit = number(cfg.get("units", {}).get(source, unit))
                if not unit or unit < 0:
                    raise ValueError("用量单位无效")
                n = D(v["tokens"]) * unit
                if n % 1:
                    errors.append("非整数 Token")
                v["tokens"] = str(n)
            if all(k in v for k in ("tokens", "input_tokens", "output_tokens")) and D(
                v["tokens"]
            ) != D(v["input_tokens"]) + D(v["output_tokens"]):
                errors.append("输入输出之和不符")
            if v.get("company") and v.get("key"):
                owners[v["key"]].add(v["company"])
            if q.get("model") and v.get("model", q["model"]) != q["model"]:
                continue
            spool.write(json.dumps([source, ref, v, errors], ensure_ascii=False) + "\n")
    # 先收集完整范围的归属，再按公司筛选，防止共享 Key 被错误分摊。
    spool.seek(0)
    for line in spool:
        source, ref, v, errors = json.loads(line)
        key = v.get("key")
        candidates = owners[key]
        company = v.get("company") or (
            next(iter(candidates))
            if len(candidates) == 1
            and (not q.get("companyId") or key in cfg.get("owners", {}))
            else None
        )
        level = v.get("level") or cfg.get("levels", {}).get(company)
        if q.get("company") and company and company != q["company"]:
            continue
        if q.get("level") and level and level != q["level"]:
            continue
        if q.get("level") and not level:
            errors.append("层级未知")
        if not company:
            errors.append("公司归属歧义" if candidates else "公司未知")
        model = v.get("model")
        valid = company and key and model and (not q.get("level") or level)
        if valid:
            for g in ((company, key), (company, key, model)):
                issues[g].update(source + " " + x for x in errors)
                a = groups[g].setdefault(source, dict(rows=0))
                a["rows"] += 1
                for k in METRICS[source].split():
                    # 任一明细缺值，整组该指标不可比。真实的 0 可以参与计算。
                    a[k] = (
                        a.get(k, D(0)) + D(v[k])
                        if k in v and a.get(k, 0) is not None
                        else None
                    )
                if "price" in v:
                    a.setdefault("prices", set()).add(D(v["price"]))
            counts[source] += 1
        else:
            rejected += 1
        trace(
            dict(
                source=source,
                ref=ref,
                company=company,
                accepted=bool(valid),
                errors=errors,
                fields=v,
            )
        )
    output = {"keys": [], "models": []}
    for g, data in sorted(groups.items(), key=lambda item: -len(item[0])):
        err = issues[g]
        if rejected:
            err.add("存在未归属记录，范围待确认")
        delta = {}
        for s in SOURCES:
            if s not in data:
                err.add("缺源 " + s)
                continue
            if "prices" in data[s]:
                data[s]["prices"] = sorted(data[s]["prices"])
            for k in METRICS[s].split():
                base = "ops" if k == "charge" else "upstream"
                if s == base:
                    continue
                x, y = data[s].get(k), data.get(base, {}).get(k)
                # 收费仅对运营与企业，厂商应付仅对成本。
                d = x - y if None not in (x, y) else None
                name = f"{s}-{base}.{k}"
                delta[name] = d
                if (
                    d is not None
                    and abs(d) > r["tokens" if k == "tokens" else "amount"]
                ):
                    err.add(name + " 超差")
        if len(g) == 3:
            up = data.get("upstream", {})
            cost = up.get("cost")
            charge = data.get("ops", {}).get("charge")
            if (
                cost is not None
                and charge is not None
                and cost <= r["low"]
                and charge > r["high"]
            ):
                err.add("厂商低额但运营收费过高")
            a, b = up.get("prices", []), data.get("raw", {}).get("prices", [])
            if a and b:
                if len(a) != len(b) or any(
                    abs(x - y) > x * r["price_ratio"] for x, y in zip(a, b)
                ):
                    err.add("上游与原始账单单价偏差过大")
            if err:
                issues[g[:2]].add("下属模型异常")
        output["models" if len(g) == 3 else "keys"].append(
            dict(
                group=g, sources=data, delta=delta, reasons=sorted(err), passed=not err
            )
        )
    return dict(
        passed=bool(groups) and not rejected and not any(issues.values()),
        filters=q,
        counts=dict(counts),
        missing_sources=[s for s in SOURCES if not counts[s]],
        rejected=rejected,
        rules=rules,
        **output,
    )
