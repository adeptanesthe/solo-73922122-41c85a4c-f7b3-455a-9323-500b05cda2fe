from __future__ import annotations

import os
from typing import Any

from flask import Flask, g, has_request_context, jsonify, render_template, request
from flask.json.provider import DefaultJSONProvider

from .engine import ApiError, MatchingEngine
from .scenarios import SCENARIOS, run_scenario


# JavaScript Number can only represent integers in [-2^53+1, 2^53-1] exactly.
JS_SAFE_INTEGER_MAX = 2**53 - 1
JS_SAFE_INTEGER_MIN = -(2**53 - 1)

engine = MatchingEngine()


def _stringify_unsafe_integers(value: Any) -> Any:
    """Recursively render integers outside the JavaScript safe range as
    decimal strings so the browser never rounds them through ``Number``.

    ``bool`` is deliberately checked first because it is a subclass of ``int``.
    Everything that is already JSON-safe (strings, floats, None, ...) is left
    untouched, so safe-range integers keep their numeric JSON type.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        if value > JS_SAFE_INTEGER_MAX or value < JS_SAFE_INTEGER_MIN:
            return str(value)
        return value
    if isinstance(value, dict):
        return {key: _stringify_unsafe_integers(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_stringify_unsafe_integers(item) for item in value]
    return value


class IntegerSafeJSONProvider(DefaultJSONProvider):
    """JSON provider with a per-request big-integer encoding.

    When the request opts in via ``?bigint=string`` or the
    ``X-BigInt: string`` header, integers beyond the JavaScript safe range
    are serialized as decimal strings for the browser UI.  Without the
    opt-in, responses keep their historical numeric field types.
    """

    def dumps(self, obj: Any, **kwargs: Any) -> str:
        if has_request_context() and g.get("bigint_as_string"):
            obj = _stringify_unsafe_integers(obj)
        return super().dumps(obj, **kwargs)


def create_app() -> Flask:
    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
    )
    # Per-request big-integer encoding (Flask 3.x exposes the provider as
    # ``app.json``; assigning an instance works across 3.0 and 3.1).
    app.json = IntegerSafeJSONProvider(app)
    app.config["JSON_SORT_KEYS"] = False

    @app.before_request
    def negotiate_integer_encoding() -> None:
        g.bigint_as_string = (
            request.args.get("bigint", "").strip().lower() == "string"
            or request.headers.get("X-BigInt", "").strip().lower() == "string"
        )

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
