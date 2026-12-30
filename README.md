# shtokensTools

本地 stdio MCP 对账工具。按公司与 Key ID、公司与 Key ID 与模型两个层级汇总用量、成本和收费。默认仅读取本地数据。仓库只包含源码、配置模板、Agent 技能和合成样本生成器。

## 快速验证

使用 Python 3.11 或更新版本。创建并激活虚拟环境后，在项目根目录运行以下命令。

```sh
python -m pip install -r requirements.txt
python -m pytest -q
python demo.py
python test_recon.py
```

测试在临时目录生成合成数据，模拟 HTTP 和 MySQL。demo.py 会在 examples 生成或覆盖同名示例，切勿将实际数据放入该目录。最后一条命令通过独立客户端启动 MCP 服务、读取技能、上传合成 XLSX 并检查报告。预期 K00 通过，K01 企业收费减运营收费为 −1.11 元，需复核。

## 接入 Agent

将以下模板合并到客户端配置，把尖括号占位符分别替换为虚拟环境解释器和项目内 server.py 的绝对路径。

```json
{"mcpServers":{"shtokens":{"command":"<python>","args":["<server.py>"]}}}
```

通过 read_skill 或资源 `skill://shtokens/SKILL.md` 获取说明。先用 preview 检查表头，再用生成的 examples/request.json 作为 reconcile 参数。上游文件必填，其他来源可选，缺源时不会通过。支持输入目录内的 XLSX、UTF-8 CSV 和直接传入 Base64 编码的 XLSX。每份文件最多 64 MiB，XLSX 解压总量不超过 512 MiB。

## 配置自己的数据

将 config.json 复制到仓库外，通过进程环境变量 RECON_CONFIG 指定副本。input 与 output 相对配置文件解析。为各环境单独配置目录、进程与凭据。每个文件和请求必须声明相同的 environment，使用前请人工核实来源。

新增厂商时将枚举加入 vendors，并按 preview 的结果设置列名。例如可在 mapping.upstream 增加以下条目。

```json
{"NEW_VENDOR":{"depth":1,"columns":{"vendor":"厂商","key":"资源编号","model":"模型","time":"时间","tokens":"用量","price":"单价","cost":"应付","original":"原价","discounted":"折后价"}}}
```

两层表头使用 depth 2 和斜线连接的列名。通过 aliases 归一名称，通过 owners 设置 Key 归属，levels 对应企业层级。时间范围含起点、不含终点，所有来源须使用相同时区。示例云用量按千 Token 换算，其他默认按 Token，可用 units.upstream 修改倍数。单价需统一计量单位，金额以元计。

## 可选只读数据源

下列片段仅展示公开版的通用输入约定。请按本地接口调整适配器并确认读取权限。不要将真实地址、配置、凭据、输入文件或结果提交到 Git。远程模式还需在进程中设置与配置一致的 RECON_ENV。文件优先，每源只读取一次。

```json
{"api":{"environment":"demo","base":"https://example.invalid","sources":["raw"],"paths":{"raw":"exports/sample"}}}
```

HTTPS POST 发送 JSON 并接收 XLSX。RECON_AUTH 提供完整 Authorization 值。所有请求包含 vendor，raw 和 l3 按 month 导出，ops 和 enterprise 传 start、end、page、limit。仅在已确认目标为只读导出接口后启用。

```json
{"mysql":{"environment":"demo","database":"demo","table":"events_%G_%V","batch":2000,"columns":{"time":"event_time"}}}
```

数据库仅用于 ops，禁止同时配置 HTTP ops。通过进程注入 RECON_HOST、RECON_USER、RECON_PASSWORD，使用只读账号和安全连接。配置 columns 将 time、company、vendor、key、model、tokens、cost、charge 映射到本地列。按 ISO 周切表，固定表可省略周格式符。请通过只读视图限定应纳入的交易。

## 如何复核

金额以 Decimal 计算。成本和 Token 各减上游值，收费按企业减运营。rules.amount 和 rules.tokens 设置绝对容差。模型组上游成本不超过 low 而运营收费超过 high，或单价相对偏差超过 price_ratio 时需要复核。空值不补零，归属不明不分摊。

每次运行在输出目录生成独立子目录。report.xlsx 包含两级汇总和前 2000 行追溯，result.json 保存全部汇总，detail.jsonl 保存逐行定位及问题。工具响应仅展示各级前 20 组。仅在本地受限目录保留报告。
