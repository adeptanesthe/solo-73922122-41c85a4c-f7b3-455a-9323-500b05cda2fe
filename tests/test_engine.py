import unittest

from app.engine import ApiError, MatchingEngine


class EngineTestCase(unittest.TestCase):
    def setUp(self):
        self.engine = MatchingEngine()

    def submit(self, **overrides):
        payload = {
            "client_order_id": overrides.pop("cid", None),
            "side": "buy",
            "order_type": "limit",
            "price": 100,
            "quantity": 10,
        }
        payload.update(overrides)
        payload = {key: value for key, value in payload.items() if value is not None}
        return self.engine.submit_order(payload)

    def level_ids(self, side, price):
        book = self.engine.bids if side == "buy" else self.engine.asks
        return list(book[price])

    def test_reject_non_positive_and_non_integer_values(self):
        for price in (0, -1, "1.5", True, None):
            with self.subTest(price=price):
                with self.assertRaises(ApiError):
                    self.submit(cid=f"bad-price-{price!r}", price=price)

        for quantity in (0, -3, "2.25", False, []):
            with self.subTest(quantity=quantity):
                with self.assertRaises(ApiError):
                    self.submit(cid=f"bad-qty-{quantity!r}", quantity=quantity)

    def test_iceberg_requires_display_quantity_not_greater_than_total(self):
        with self.assertRaises(ApiError):
            self.submit(cid="ICE-NO-DISPLAY", side="sell", order_type="iceberg", quantity=10)

        with self.assertRaises(ApiError):
            self.submit(
                cid="ICE-BAD-DISPLAY",
                side="sell",
                order_type="iceberg",
                quantity=10,
                display_quantity=11,
            )

    def test_limit_order_with_display_size_is_treated_as_iceberg(self):
        result = self.submit(
            cid="S-PEAK",
            side="sell",
            order_type="limit",
            price=100,
            quantity=9,
            display_quantity=3,
        )
        self.assertEqual(result["order"]["order_type"], "iceberg")
        self.assertEqual(self.engine.orders["S-PEAK"].visible_quantity, 3)

    def test_price_priority_and_trade_at_maker_price(self):
        self.submit(cid="B-LOW", side="buy", price=98, quantity=10)
        self.submit(cid="B-HIGH", side="buy", price=102, quantity=6)
        self.submit(cid="S-CROSS", side="sell", price=90, quantity=8)

        trades = self.engine.trades
        self.assertEqual([(t.buy_order_id, t.sell_order_id, t.price, t.quantity) for t in trades], [
            ("B-HIGH", "S-CROSS", 102, 6),
            ("B-LOW", "S-CROSS", 98, 2),
        ])
        self.assertEqual(self.engine.orders["B-LOW"].remaining_quantity, 8)
        self.assertEqual(self.level_ids("buy", 98), ["B-LOW"])

    def test_same_price_fifo_for_ordinary_orders(self):
        self.submit(cid="S-1", side="sell", price=100, quantity=5)
        self.submit(cid="S-2", side="sell", price=100, quantity=5)
        self.submit(cid="B-1", side="buy", price=100, quantity=3)

        self.assertEqual([t.sell_order_id for t in self.engine.trades], ["S-1"])
        self.assertEqual(self.level_ids("sell", 100), ["S-1", "S-2"])
        self.assertEqual(self.engine.orders["S-1"].visible_quantity, 2)

    def test_iceberg_refill_moves_to_tail_and_incoming_order_continues(self):
        self.submit(
            cid="S-ICE",
            side="sell",
            order_type="iceberg",
            price=100,
            quantity=30,
            display_quantity=10,
        )
        self.submit(cid="S-A", side="sell", price=100, quantity=5)
        self.submit(cid="S-B", side="sell", price=100, quantity=8)

        # Initial visible FIFO is ICE -> A -> B.
        self.assertEqual(self.level_ids("sell", 100), ["S-ICE", "S-A", "S-B"])

        self.submit(cid="B-SWEEP", side="buy", price=102, quantity=15)

        self.assertEqual(
            [(t.buy_order_id, t.sell_order_id, t.price, t.quantity) for t in self.engine.trades],
            [
                ("B-SWEEP", "S-ICE", 100, 10),
                ("B-SWEEP", "S-A", 100, 5),
            ],
        )

        ice = self.engine.orders["S-ICE"]
        self.assertEqual((ice.remaining_quantity, ice.visible_quantity, ice.hidden_quantity), (20, 10, 10))
        self.assertEqual(self.engine.orders["S-B"].remaining_quantity, 8)
        self.assertEqual(self.level_ids("sell", 100), ["S-B", "S-ICE"])
        self.assertEqual(self.engine.orders["B-SWEEP"].status, "filled")

        refill_events = [event for event in self.engine.events if event["type"] == "iceberg_refilled"]
        self.assertEqual(len(refill_events), 1)
        self.assertEqual(refill_events[0]["data"]["queue"], ["S-A", "S-B", "S-ICE"])

    def test_incoming_order_can_hit_refilled_iceberg_after_other_orders(self):
        self.submit(
            cid="S-ICE",
            side="sell",
            order_type="iceberg",
            price=10,
            quantity=25,
            display_quantity=5,
        )
        self.submit(cid="S-N", side="sell", price=10, quantity=5)
        self.submit(cid="B-12", side="buy", order_type="fok", price=11, quantity=12)

        self.assertEqual(
            [(t.sell_order_id, t.quantity) for t in self.engine.trades],
            [("S-ICE", 5), ("S-N", 5), ("S-ICE", 2)],
        )
        ice = self.engine.orders["S-ICE"]
        self.assertEqual((ice.remaining_quantity, ice.visible_quantity), (18, 3))
        self.assertEqual(self.engine.orders["B-12"].status, "filled")

    def test_fok_failure_preserves_trades_quantities_and_queue(self):
        self.submit(
            cid="S-ICE",
            side="sell",
            order_type="iceberg",
            price=50,
            quantity=25,
            display_quantity=5,
        )
        self.submit(cid="S-N", side="sell", price=50, quantity=5)

        before_book = self.engine.snapshot()["book"]
        before_trade_count = len(self.engine.trades)
        before_queue = self.level_ids("sell", 50)

        result = self.submit(cid="B-FAIL", side="buy", order_type="fok", price=55, quantity=31)

        self.assertTrue(result["fok_cancelled"])
        self.assertEqual(self.engine.orders["B-FAIL"].status, "cancelled")
        self.assertEqual(len(self.engine.trades), before_trade_count)
        self.assertEqual(self.engine.snapshot()["book"], before_book)
        self.assertEqual(self.level_ids("sell", 50), before_queue)
        self.assertEqual(self.level_ids("sell", 50), ["S-ICE", "S-N"])
        self.assertEqual(
            (self.engine.orders["S-ICE"].remaining_quantity, self.engine.orders["S-N"].remaining_quantity),
            (25, 5),
        )

    def test_fok_success_uses_hidden_iceberg_reserve(self):
        self.submit(
            cid="S-ICE",
            side="sell",
            order_type="iceberg",
            price=50,
            quantity=25,
            display_quantity=5,
        )
        result = self.submit(cid="B-FOK", side="buy", order_type="fok", price=50, quantity=12)

        self.assertFalse(result["fok_cancelled"])
        self.assertEqual(sum(trade.quantity for trade in self.engine.trades), 12)
        self.assertEqual(self.engine.orders["B-FOK"].status, "filled")
        self.assertEqual(self.engine.orders["S-ICE"].remaining_quantity, 13)

    def test_cancel_removes_order_from_queue(self):
        self.submit(cid="S-1", side="sell", price=100, quantity=5)
        self.submit(cid="S-2", side="sell", price=100, quantity=7)
        self.engine.cancel_order("S-1")

        self.assertEqual(self.level_ids("sell", 100), ["S-2"])
        self.assertEqual(self.engine.orders["S-1"].status, "cancelled")

    def test_values_beyond_javascript_safe_integer_keep_exact_digits(self):
        big = 9007199254740993  # 2^53 + 1, not representable as a JS Number
        bigger = 9007199254740999

        # The web form submits decimal strings so no Number rounding occurs.
        result = self.submit(
            cid="BIG",
            side="sell",
            order_type="iceberg",
            price=str(big),
            quantity=str(bigger),
            display_quantity=str(big),
        )
        order = result["order"]
        self.assertEqual(order["price"], big)
        self.assertEqual(order["quantity"], bigger)
        self.assertEqual(order["display_quantity"], big)
        self.assertEqual(order["visible_quantity"], big)

        level = self.engine.snapshot()["book"]["asks"][0]
        self.assertEqual(level["price"], big)
        self.assertEqual(level["visible_quantity"], big)

    def test_big_fok_failure_and_success_preserve_exact_quantities(self):
        big = 9007199254740993
        small = 10
        # Resting iceberg sell order whose total quantity exceeds the JS safe
        # range; a small peak keeps the number of individual fills bounded.
        self.submit(
            cid="S-BIG",
            side="sell",
            order_type="iceberg",
            price=big,
            quantity=str(big),
            display_quantity=str(small),
        )

        before_book = self.engine.snapshot()["book"]
        before_trades = len(self.engine.trades)

        # Asking for more than available kills the FOK without touching the book.
        failed = self.submit(
            cid="B-BIG-FAIL", side="buy", order_type="fok", price=big, quantity=str(big + 1)
        )
        self.assertTrue(failed["fok_cancelled"])
        self.assertEqual(self.engine.orders["B-BIG-FAIL"].status, "cancelled")
        self.assertEqual(len(self.engine.trades), before_trades)
        self.assertEqual(self.engine.snapshot()["book"], before_book)
        self.assertEqual(self.engine.orders["S-BIG"].remaining_quantity, big)

        # A small fill still crosses at the big-integer price and the maker's
        # remainder stays an exact big integer (no float/Number rounding).
        fill = self.submit(cid="B-BIG-OK", side="buy", order_type="fok", price=big, quantity=small)
        self.assertTrue(fill["filled"])
        self.assertEqual(self.engine.trades[-1].price, big)
        self.assertEqual(self.engine.trades[-1].quantity, small)
        self.assertEqual(self.engine.orders["S-BIG"].remaining_quantity, big - small)


if __name__ == "__main__":
    unittest.main()
