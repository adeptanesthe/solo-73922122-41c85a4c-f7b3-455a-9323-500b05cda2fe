from __future__ import annotations

import os
from typing import Any

from flask import Flask, jsonify, render_template, request

from .engine import ApiError, MatchingEngine
from .scenarios import SCENARIOS, run_scenario


engine = MatchingEngine()


def create_app() -> Flask:
    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
    )
    app.config["JSON_SORT_KEYS"] = False

    @app.get("/")
    def index() -> str:
        return render_template("index.html")

    @app.get("/healthz")
    def healthz() -> Any:
        return jsonify({"ok": True, "service": "iceberg-matching-lab"})

    @app.get("/api/state")
    def get_state() -> Any:
        return jsonify(engine.snapshot())

    @app.post("/api/orders")
    def create_order() -> Any:
        payload = request.get_json(silent=True)
        result = engine.submit_order(payload if isinstance(payload, dict) else {})
        # The engine already includes a full snapshot.  Keep top-level state for
        # a convenient contract and also return order/receipt fields.
        response = {key: value for key, value in result.items() if key != "state"}
        response["state"] = result["state"]
        return jsonify(response)

    @app.post("/api/orders/<order_id>/cancel")
    def cancel_order(order_id: str) -> Any:
        return jsonify(engine.cancel_order(order_id))

    @app.post("/api/reset")
    def reset_state() -> Any:
        payload = request.get_json(silent=True)
        engine.reset()
        if isinstance(payload, dict) and payload.get("scenario"):
            result = run_scenario(engine, str(payload["scenario"]))
            return jsonify(result)
        return jsonify({"ok": True, "state": engine.snapshot()})

    @app.get("/api/scenarios")
    def list_scenarios() -> Any:
        return jsonify(
            {
                "scenarios": [
                    {
                        "id": scenario["id"],
                        "name": scenario["name"],
                        "summary": scenario["summary"],
                        "expected": scenario["expected"],
                        "steps": scenario["steps"],
                    }
                    for scenario in SCENARIOS.values()
                ]
            }
        )

    @app.post("/api/scenarios/<scenario_id>/run")
    def execute_scenario(scenario_id: str) -> Any:
        return jsonify(run_scenario(engine, scenario_id))

    @app.errorhandler(ApiError)
    def handle_api_error(error: ApiError) -> tuple[Any, int]:
        return jsonify({"ok": False, "error": error.message, "details": error.details}), error.status_code

    @app.errorhandler(404)
    def handle_not_found(_error: Any) -> tuple[Any, int]:
        return jsonify({"ok": False, "error": "资源不存在"}), 404

    @app.errorhandler(405)
    def handle_method_not_allowed(_error: Any) -> tuple[Any, int]:
        return jsonify({"ok": False, "error": "请求方法不允许"}), 405

    @app.errorhandler(500)
    def handle_internal_error(error: Any) -> tuple[Any, int]:
        return jsonify({"ok": False, "error": "服务器内部错误"}), 500

    return app


app = create_app()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    app.run(host="0.0.0.0", port=port, threaded=True, debug=False)
