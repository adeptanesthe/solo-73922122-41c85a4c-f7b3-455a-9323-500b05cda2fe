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


if __name__ == "__main__":
    unittest.main()
