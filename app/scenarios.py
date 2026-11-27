from __future__ import annotations

from typing import Any


SCENARIOS: dict[str, dict[str, Any]] = {
    "iceberg-priority": {
        "id": "iceberg-priority",
        "name": "冰山补量与同价让位",
        "summary": "观察冰山卖单展示量耗尽后，补单排到 S-B 后面，当前买单仍继续成交。",
        "expected": [
            "S-ICE 先成交展示量 10，价格为挂单价 100。",
            "S-ICE 补出 10 并转到 100 卖档队尾。",
            "当前 B-SWEEP 继续与 S-A 成交 5；买单正好完成。",
            "最终 100 卖档队列是 S-B(8) → S-ICE(显10/余20)。",
        ],
        "steps": [
            {
                "label": "挂冰山卖单 S-ICE：30 @100，单次展示 10",
                "payload": {
                    "client_order_id": "S-ICE",
                    "side": "sell",
                    "order_type": "iceberg",
                    "price": 100,
                    "quantity": 30,
                    "display_quantity": 10,
                },
            },
            {
                "label": "排队普通卖单 S-A：5 @100",
                "payload": {
                    "client_order_id": "S-A",
                    "side": "sell",
                    "order_type": "limit",
                    "price": 100,
                    "quantity": 5,
                },
            },
            {
                "label": "排队普通卖单 S-B：8 @100",
                "payload": {
                    "client_order_id": "S-B",
                    "side": "sell",
                    "order_type": "limit",
                    "price": 100,
                    "quantity": 8,
                },
            },
            {
                "label": "提交 B-SWEEP：限价 102 买入 15",
                "payload": {
                    "client_order_id": "B-SWEEP",
                    "side": "buy",
                    "order_type": "limit",
                    "price": 102,
                    "quantity": 15,
                },
            },
        ],
    },
    "price-priority": {
        "id": "price-priority",
        "name": "价格优先与对手价成交",
        "summary": "更早排队的 98 买价会让位于更优的 102 买价，且卖单按对手挂单价成交。",
        "expected": [
            "虽 B-LOW 更早入队，S-CROSS 先与 102 的 B-HIGH 成交 6 @102。",
            "B-HIGH 全成后，剩余 2 股与 98 的 B-LOW 成交 @98。",
            "B-LOW 剩余 8 留在 98 买档。",
        ],
        "steps": [
            {
                "label": "先挂 B-LOW：10 @98",
                "payload": {
                    "client_order_id": "B-LOW",
                    "side": "buy",
                    "order_type": "limit",
                    "price": 98,
                    "quantity": 10,
                },
            },
            {
                "label": "再挂更优价格 B-HIGH：6 @102",
                "payload": {
                    "client_order_id": "B-HIGH",
                    "side": "buy",
                    "order_type": "limit",
                    "price": 102,
                    "quantity": 6,
                },
            },
            {
                "label": "提交 S-CROSS：90 限价卖出 8",
                "payload": {
                    "client_order_id": "S-CROSS",
                    "side": "sell",
                    "order_type": "limit",
                    "price": 90,
                    "quantity": 8,
                },
            },
        ],
    },
    "fok-atomic": {
        "id": "fok-atomic",
        "name": "FOK 失败不变、成功吃补量",
        "summary": "31 手超过盘口总量时整笔撤销；随后 12 手 FOK 可以吃到冰山补出的份额。",
        "expected": [
            "盘口为 S-ICE 总量25(展示5) + S-N 5，可成交量共 30。",
            "B-FAIL 求 31 无法整笔成交：无成交、挂单余量和队列不变，订单标记 cancelled。",
            "B-OK 求 12 整笔成交：S-ICE 5、S-N 5、补量后的 S-ICE 再成交 2。",
            "最终 S-ICE 余 18，当前展示 3。",
        ],
        "steps": [
            {
                "label": "挂冰山卖单 S-ICE-F：25 @50，展示 5",
                "payload": {
                    "client_order_id": "S-ICE-F",
                    "side": "sell",
                    "order_type": "iceberg",
                    "price": 50,
                    "quantity": 25,
                    "display_quantity": 5,
                },
            },
            {
                "label": "挂普通卖单 S-N-F：5 @50",
                "payload": {
                    "client_order_id": "S-N-F",
                    "side": "sell",
                    "order_type": "limit",
                    "price": 50,
                    "quantity": 5,
                },
            },
            {
                "label": "提交 B-FAIL：FOK 55 买入 31（应失败）",
                "payload": {
                    "client_order_id": "B-FAIL",
                    "side": "buy",
                    "order_type": "fok",
                    "price": 55,
                    "quantity": 31,
                },
            },
            {
                "label": "提交 B-OK：FOK 55 买入 12（应成功）",
                "payload": {
                    "client_order_id": "B-OK",
                    "side": "buy",
                    "order_type": "fok",
                    "price": 55,
                    "quantity": 12,
                },
            },
        ],
    },
}


def run_scenario(engine: Any, scenario_id: str) -> dict[str, Any]:
    scenario = SCENARIOS.get(scenario_id)
    if scenario is None:
        from .engine import NotFoundError

        raise NotFoundError(f"找不到样例 {scenario_id}")

    engine.reset()
    step_results: list[dict[str, Any]] = []
    for index, step in enumerate(scenario["steps"], start=1):
        result = engine.submit_order(step["payload"])
        step_results.append(
            {
                "sequence": index,
                "label": step["label"],
                "payload": step["payload"],
                "order": result.get("order"),
                "filled": result.get("filled"),
                "fok_cancelled": result.get("fok_cancelled", False),
            }
        )

    return {
        "scenario": {key: value for key, value in scenario.items() if key != "steps"}
        | {"steps": scenario["steps"]},
        "step_results": step_results,
        "state": engine.snapshot(),
    }
