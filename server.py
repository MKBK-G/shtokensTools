"""本地 stdio 入口，Agent 无权更改连接配置。"""

import json
import logging
import os
from pathlib import Path
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, ConfigDict

from report import HOME, run
from sources import local, rows

app = FastMCP("shtokens", log_level="ERROR")


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")
    environment: str
    path: str | None = None
    base64: str | None = None


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid")
    environment: str
    vendor: str
    start: str
    end: str
    company: str | None = None
    level: str | None = None
    model: str | None = None
    companyId: str | None = None
    modelId: str | None = None
    apiKeyId: str | None = None


def settings():
    p = Path(os.getenv("RECON_CONFIG", HOME / "config.json")).resolve()
    c = json.loads(p.read_text(encoding="utf-8-sig"))
    return c, (p.parent / c["input"]).resolve(), (p.parent / c["output"]).resolve()


@app.resource("skill://shtokens/SKILL.md", mime_type="text/markdown")
@app.tool()
def read_skill() -> str:
    """读取中文使用说明和对账口径。"""
    return (HOME / "SKILL.md").read_text(encoding="utf8")


@app.tool()
def preview(
    file: Input,
    vendor: str,
    source: Literal["upstream", "raw", "l3", "ops", "enterprise"] = "upstream",
) -> dict[str, Any]:
    """预览文件的表头与标准字段映射。"""
    try:
        c, root, _ = settings()
        if file.environment != c["environment"] or vendor not in c["vendors"]:
            raise ValueError
        opt = c.get("mapping", {}).get(source, {})
        if source == "upstream":
            opt = opt.get(vendor, {})
        return next(
            rows(
                *local(file.model_dump(exclude_none=True), root),
                source,
                vendor,
                opt,
                True,
            )
        )
    except Exception:
        raise ValueError("预览失败，请检查环境、路径和表头配置") from None


@app.tool(name="reconcile")
def check(files: dict[str, Input], query: Query) -> dict[str, Any]:
    """必须传 upstream。可传 raw、l3、ops、enterprise。时间左闭右开。返回前20组及完整报告目录。"""
    try:
        c, root, out = settings()
        return run(
            {k: v.model_dump(exclude_none=True) for k, v in files.items()},
            query.model_dump(exclude_none=True),
            c,
            root,
            out,
        )
    except Exception as ex:
        raise ValueError(
            "执行失败，请检查环境、映射、数据源和渲染依赖。错误类型 "
            + type(ex).__name__
        ) from None


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    app.run(transport="stdio")
