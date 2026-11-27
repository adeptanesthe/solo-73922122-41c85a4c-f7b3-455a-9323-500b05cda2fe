import json
import unittest

from app.server import app, engine


class ApiTestCase(unittest.TestCase):
    def setUp(self):
        engine.reset()
        self.client = app.test_client()

    def test_page_loads(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("冰山单撮合演练台", html)
        self.assertIn("/static/app.js", html)

    def test_health_and_state(self):
        health = self.client.get("/healthz")
        self.assertEqual(health.status_code, 200)
        self.assertTrue(health.get_json()["ok"])

        state = self.client.get("/api/state")
        self.assertEqual(state.status_code, 200)
        self.assertEqual(state.get_json()["trades"], [])
        self.assertIn("bids", state.get_json()["book"])

    def test_order_api_validation_error(self):
        response = self.client.post("/api/orders", json={"side": "buy", "price": 0, "quantity": 10})
        self.assertEqual(response.status_code, 400)
        self.assertIn("error", response.get_json())

    def test_order_submission_and_reset(self):
        response = self.client.post(
            "/api/orders",
            json={"side": "buy", "order_type": "limit", "price": 10, "quantity": 5},
        )
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload["accepted"])
        self.assertEqual(payload["state"]["stats"]["order_count"], 1)

        reset = self.client.post("/api/reset", json={})
        self.assertEqual(reset.status_code, 200)
        self.assertEqual(reset.get_json()["state"]["stats"]["order_count"], 0)

    def test_scenarios_endpoint_and_iceberg_scenario(self):
        listing = self.client.get("/api/scenarios")
        self.assertEqual(listing.status_code, 200)
        ids = {item["id"] for item in listing.get_json()["scenarios"]}
        self.assertEqual(ids, {"iceberg-priority", "price-priority", "fok-atomic"})

        response = self.client.post("/api/scenarios/iceberg-priority/run")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        state = data["state"]

        self.assertEqual(
            [(trade["buy_order_id"], trade["sell_order_id"], trade["quantity"]) for trade in state["trades"]],
            [("B-SWEEP", "S-ICE", 10), ("B-SWEEP", "S-A", 5)],
        )
        ask_level_100 = next(level for level in state["book"]["asks"] if level["price"] == 100)
        self.assertEqual([entry["order_id"] for entry in ask_level_100["queue"]], ["S-B", "S-ICE"])

    def test_fok_scenario_contains_failed_and_successful_steps(self):
        response = self.client.post("/api/scenarios/fok-atomic/run")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()

        failed_step = next(step for step in data["step_results"] if step["order"]["id"] == "B-FAIL")
        ok_step = next(step for step in data["step_results"] if step["order"]["id"] == "B-OK")
        self.assertTrue(failed_step["fok_cancelled"])
        self.assertFalse(ok_step["fok_cancelled"])
        self.assertTrue(ok_step["filled"])

        trade_qty = sum(trade["quantity"] for trade in data["state"]["trades"])
        self.assertEqual(trade_qty, 12)

    def test_default_response_keeps_numeric_types_for_big_integers(self):
        big = 9007199254740993  # 2^53 + 1
        response = self.client.post(
            "/api/orders",
            json={"side": "buy", "order_type": "limit", "price": big, "quantity": big},
        )
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        # Historical contract: integers stay JSON numbers in the default body.
        self.assertEqual(payload["order"]["price"], big)
        self.assertEqual(payload["order"]["quantity"], big)
        self.assertIsInstance(payload["order"]["price"], int)

        state = self.client.get("/api/state").get_json()
        self.assertEqual(state["orders"][0]["price"], big)
        self.assertEqual(state["stats"]["best_bid"], big)

        # And the raw bytes really carry the full digit sequence unrounded.
        raw = self.client.get("/api/state").get_data(as_text=True)
        self.assertIn(str(big), raw)

    def test_bigint_string_encoding_via_query_parameter(self):
        big = 9007199254740993
        safe_price = 100
        self.client.post(
            "/api/orders",
            json={
                "side": "sell",
                "order_type": "iceberg",
                "price": big,
                "quantity": big,
                "display_quantity": 7,
            },
        )
        self.client.post(
            "/api/orders",
            json={"side": "buy", "order_type": "limit", "price": safe_price, "quantity": 3},
        )

        response = self.client.get("/api/state?bigint=string")
        raw = response.get_data(as_text=True)
        encoded = response.get_json()

        # get_json() keeps quoted big values as Python strings while numeric
        # safe-range values stay ints; the exact digits must survive either way.
        sell_order = next(order for order in encoded["orders"] if order["side"] == "sell")
        buy_order = next(order for order in encoded["orders"] if order["side"] == "buy")
        self.assertIsInstance(sell_order["price"], str)
        self.assertEqual(sell_order["price"], str(big))
        self.assertEqual(sell_order["quantity"], str(big))
        self.assertEqual(buy_order["price"], safe_price)
        self.assertIsInstance(buy_order["price"], int)
        self.assertEqual(sell_order["visible_quantity"], 7)

        # Verify the raw JSON wire format directly: big values quoted,
        # safe values unquoted.  Note big - 100 = 9007199254740893 is still
        # inside the JS safe range, so the spread correctly stays numeric.
        self.assertIn(f'"price":"{big}"', raw)
        self.assertIn(f'"quantity":"{big}"', raw)
        self.assertIn(f'"remaining_quantity":"{big}"', raw)
        self.assertIn(f'"spread":{big - safe_price}', raw)
        self.assertIn('"visible_quantity":7', raw)
        self.assertIn(f'"best_bid":{safe_price}', raw)

    def test_bigint_string_encoding_via_header(self):
        huge = 10**30
        # Small bid + huge ask so the spread itself exceeds the safe range.
        self.client.post(
            "/api/orders",
            json={"side": "buy", "order_type": "limit", "price": 100, "quantity": huge},
        )
        self.client.post(
            "/api/orders",
            json={"side": "sell", "order_type": "limit", "price": huge, "quantity": 1},
        )
        response = self.client.get("/api/state", headers={"X-BigInt": "string"})
        raw = response.get_data(as_text=True)
        self.assertIn(f'"price":"{huge}"', raw)
        self.assertIn(f'"quantity":"{huge}"', raw)
        self.assertIn(f'"spread":"{huge - 100}"', raw)
        # The default response must keep the numeric wire type.
        default_raw = self.client.get("/api/state").get_data(as_text=True)
        self.assertIn(f'"price":{huge}', default_raw)
        self.assertIn(f'"spread":{huge - 100}', default_raw)

    def test_big_integer_string_submitted_from_web_form_is_matched_exactly(self):
        big = 9007199254740993
        # The browser sends decimal strings rather than JSON numbers.  A small
        # iceberg peak keeps the number of fills small while price and total
        # quantity both exceed the JavaScript safe-integer range.
        resting = self.client.post(
            "/api/orders",
            data=json.dumps(
                {
                    "side": "sell",
                    "order_type": "iceberg",
                    "price": str(big),
                    "quantity": str(big),
                    "display_quantity": "7",
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(resting.status_code, 200)

        crossing = self.client.post(
            "/api/orders?bigint=string",
            data=json.dumps({"side": "buy", "order_type": "fok", "price": str(big), "quantity": "7"}),
            content_type="application/json",
        )
        self.assertEqual(crossing.status_code, 200)
        receipt = crossing.get_json()
        self.assertTrue(receipt["filled"])
        self.assertEqual(str(receipt["state"]["trades"][0]["price"]), str(big))
        self.assertEqual(receipt["state"]["trades"][0]["quantity"], 7)
        self.assertEqual(str(receipt["state"]["orders"][0]["remaining_quantity"]), str(big - 7))
        # On the wire the big trade price is a quoted decimal string.
        raw = crossing.get_data(as_text=True)
        self.assertIn(f'"price":"{big}"', raw)


if __name__ == "__main__":
    unittest.main()
