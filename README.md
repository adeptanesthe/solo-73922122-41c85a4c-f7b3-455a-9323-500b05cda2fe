# 冰山单撮合演练台（Flask + Docker Compose）

给量化研究员/交易机制教学用的单标的合成订单演练页。可以提交正整数价格、正整数数量的限价买卖单，观察：

- 价格优先；
- 同价按入队先后 FIFO；
- 成交价取对手挂单价，而不是来单价格；
- 普通限价单未成交余量入簿；
- 冰山单设置单次展示量，展示份额耗尽后补量并排到同价队尾；
- 补量后当前来单仍继续撮合；
- FOK 先判断能否在限价内整笔成交，可吃冰山隐藏/补出份额；凑不齐时不产生成交，挂单余量和队列不变；
- 网页展示每笔成交的买单号、卖单号、价格、数量，以及每个盘口档位的可见 FIFO 队列。

## 超大整数（超出 JavaScript 安全整数范围）

JavaScript `Number` 只能精确表示 `-(2^53-1)` 到 `2^53-1` 之间的整数。本演练台的价格、数量和冰山展示量均为整数，为避免网页在这个范围之外丢精度：

- **网页表单**：价格、数量、单次展示量输入框为文本数字输入，提交前用 `BigInt` 校验正整数，并以**十进制字符串**放进 JSON 报单（引擎同时接受 JSON 数字和整数字符串，撮合全程按 Python 任意精度整数执行，不会改写输入值）。
- **网页读取行情**：前端对所有 `/api/*` 请求附带 `?bigint=string`（也支持请求头 `X-BigInt: string`）。开启后，响应里超出 JS 安全范围的整数会被序列化为十进制**字符串**，安全范围内的整数仍是 JSON 数字；页面据此完整显示委托/成交的价格、数量，以及盘口最优价、价差和各档可见总量。
- **默认 API 响应不变**：不带上述参数/请求头时，字段类型与历史完全一致（整数仍是 JSON 数字、原始字节保留完整数字，不做四舍五入）；既有直接调用 `/api/*` 的客户端无需改动。
- 页面上的价差等派生值也通过 `BigInt` 计算，不再走 `Number` 运算。

> 这是内存态教学撮合器，重启服务或点击“清空重置”后数据消失；不连接真实行情或交易通道。

## Docker Compose 启动

```bash
docker compose up --build
```

打开：<http://localhost:8000>

健康检查：

```bash
curl http://localhost:8000/healthz
```

停止：

```bash
docker compose down
```

## 本地直接运行

```bash
python3 -m pip install -r requirements.txt
python3 -m app.server
# 或：PORT=8000 python3 -m app.server
```

打开 <http://127.0.0.1:8000>。

## 网页样例

页面左侧“网页样例剧本”提供三个可运行样例。每个样例都可以：

- **▶ 分步播放**：自动重置后逐步报单，约每秒执行一步，便于观察队列变化；
- **⚡ 直接出结果**：调用后端样例接口一次跑完；
- 展开步骤后点击任一步的“填入表单”，再手动提交。

### 1. 冰山补量与同价让位

报单顺序：

1. `S-ICE`：卖出，冰山，30 @ 100，单次展示 10；
2. `S-A`：卖出，普通，5 @ 100；
3. `S-B`：卖出，普通，8 @ 100；
4. `B-SWEEP`：买入，普通限价，15 @ 102。

预期：

| 成交号 | 买单 | 卖单 | 价格 | 数量 |
| --- | --- | --- | ---: | ---: |
| T-0001 | B-SWEEP | S-ICE | 100 | 10 |
| T-0002 | B-SWEEP | S-A | 100 | 5 |

`S-ICE` 的第一个展示份额 10 吃完后补出 10，并从队首转到 100 卖档队尾。最终 100 卖档可见队列为：

```text
S-B(可见 8) → S-ICE(可见 10，隐藏 10，总余 20)
```

虽然 `B-SWEEP` 的限价是 102，两笔成交都按对手挂单价 100 成交。

### 2. 价格优先与对手价成交

1. `B-LOW`：买入 10 @ 98；
2. `B-HIGH`：买入 6 @ 102；
3. `S-CROSS`：卖出 8 @ 90。

预期先和价格更优但更晚入队的 `B-HIGH` 成交 6 @ 102，再和 `B-LOW` 成交 2 @ 98。`B-LOW` 剩余 8 留在 98 买档。

### 3. FOK 失败不变、成功吃补量

1. `S-ICE-F`：卖出，冰山，25 @ 50，展示 5；
2. `S-N-F`：卖出，普通，5 @ 50；
3. `B-FAIL`：FOK 买入 31 @ 55；
4. `B-OK`：FOK 买入 12 @ 55。

盘口总量为 25 + 5 = 30，因此 `B-FAIL` 无法整笔成交：状态为 `cancelled`，不产生成交，冰山和普通卖单的余量、可见量、队列顺序均不变。

随后 `B-OK` 可以整笔成交 12，成交序列为：

```text
S-ICE-F 5 → S-N-F 5 → 补量后的 S-ICE-F 2
```

最终 `S-ICE-F` 总余量 18、当前可见 3。

## HTTP API 速览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/` | 演练网页 |
| GET | `/healthz` | 健康检查 |
| GET | `/api/state` | 订单、成交、盘口队列、事件快照 |
| POST | `/api/orders` | 提交订单 |
| POST | `/api/orders/<order_id>/cancel` | 撤销未完成订单并移出队列 |
| POST | `/api/reset` | 清空内存状态 |
| GET | `/api/scenarios` | 获取网页样例定义 |
| POST | `/api/scenarios/<scenario_id>/run` | 重置并运行指定样例 |

报单 JSON 示例：

```bash
curl -X POST http://localhost:8000/api/orders \
  -H 'Content-Type: application/json' \
  -d '{
    "client_order_id": "S-ICE",
    "side": "sell",
    "order_type": "iceberg",
    "price": 100,
    "quantity": 30,
    "display_quantity": 10
  }'
```

字段约定：

- `side`：`buy` 或 `sell`；
- `price`、`quantity`：必须是正整数；
- `order_type`：`limit`、`iceberg` 或 `fok`；
- 冰山单必须提供正整数 `display_quantity`，且不大于总量；
- `client_order_id` 可选；不传时生成 `O-0001` 风格单号。
- 为兼容常见 JSON 写法，`order_type=limit` 但携带 `display_quantity` 时也会按冰山单处理。
- 价格/数量/展示量可以是 JSON 整数或整数字符串；字符串适合承载超出 JS 安全范围（`2^53-1`）的值。
- 读取接口加 `?bigint=string` 或请求头 `X-BigInt: string` 时，超出 JS 安全范围的整数以十进制字符串返回；默认响应保持原有数字字段类型。

## 自测

```bash
PYTHONPATH=. python3 -m unittest discover -s tests -v
node --check app/static/app.js
```

已覆盖：

- 正整数校验；
- 价格优先；
- 同价 FIFO；
- 对手挂单价成交；
- 普通单余量入簿；
- 冰山补量和队尾重排；
- 当前来单继续撮合；
- FOK 成功吃到隐藏/补出份额；
- FOK 失败时成交、余量、队列不变；
- 撤单移出队列；
- 超出 JS 安全整数范围的价格/数量/展示量按输入整数精确撮合与展示（字符串报单、`bigint=string` 编码、默认响应字段类型不变）；
- Flask 页面、API 和三个样例接口。

## 目录结构

```text
app/
  engine.py             # 线程安全的内存撮合引擎与快照
  scenarios.py          # 网页样例剧本
  server.py             # Flask 路由
  templates/index.html  # 演练页
  static/app.js         # 渲染、表单、分步播放
  static/styles.css     # 页面样式
tests/                  # 引擎与 API 自测
Dockerfile
compose.yaml
requirements.txt
```
