from __future__ import annotations

import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, Optional


SIDES = ("buy", "sell")
ORDER_TYPES = ("limit", "iceberg", "fok")


class ApiError(Exception):
    """Operational error that can be rendered as a JSON response."""

    status_code = 400

    def __init__(self, message: str, status_code: Optional[int] = None, details: Any = None):
        super().__init__(message)
        self.message = message
        if status_code is not None:
            self.status_code = status_code
        self.details = details


class ValidationError(ApiError):
    status_code = 400


class NotFoundError(ApiError):
    status_code = 404


class ConflictError(ApiError):
    status_code = 409


@dataclass
class Order:
    id: str
    side: str
    order_type: str
    price: int
    quantity: int
    remaining_quantity: int
    created_seq: int
    display_quantity: Optional[int] = None
    filled_quantity: int = 0
    visible_quantity: int = 0
    status: str = "open"
    cancel_reason: Optional[str] = None
    created_at: float = field(default_factory=time.time)

    @property
    def hidden_quantity(self) -> int:
        return max(0, self.remaining_quantity - self.visible_quantity)


@dataclass
class Trade:
    sequence: int
    trade_id: str
    buy_order_id: str
    sell_order_id: str
    price: int
    quantity: int
    maker_order_id: str
    taker_order_id: str
    executed_at: float = field(default_factory=time.time)


class MatchingEngine:
    """Single-symbol price/time matching engine with iceberg queue rotation.

    The engine is intentionally in-memory and guarded by an RLock.  It is a
    teaching/rehearsal implementation, not a production matching system.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.orders: dict[str, Order] = {}
            self.bids: dict[int, Deque[str]] = {}
            self.asks: dict[int, Deque[str]] = {}
            self.trades: list[Trade] = []
            self.events: list[dict[str, Any]] = []
            self.order_seq = 0
            self.trade_seq = 0
            self.event_seq = 0
            self._add_event("engine_reset", "撮合引擎已清空")

    # ------------------------------------------------------------------
    # Input parsing
    # ------------------------------------------------------------------
    @staticmethod
    def _first_present(payload: dict[str, Any], names: tuple[str, ...]) -> Any:
        for name in names:
            if name in payload:
                return payload[name]
        return None

    @classmethod
    def _positive_int(
        cls,
        payload: dict[str, Any],
        names: tuple[str, ...],
        label: str,
        *,
        required: bool = True,
    ) -> Optional[int]:
        value = cls._first_present(payload, names)
        if value is None or value == "":
            if required:
                raise ValidationError(f"{label}必须是正整数")
            return None

        if isinstance(value, bool):
            raise ValidationError(f"{label}必须是正整数，不能是布尔值")
        if isinstance(value, int):
            number = value
        elif isinstance(value, str):
            text = value.strip().replace(",", "")
            if not re.fullmatch(r"[0-9]+", text):
                raise ValidationError(f"{label}必须是正整数")
            number = int(text)
        else:
            raise ValidationError(f"{label}必须是正整数")

        if number <= 0:
            raise ValidationError(f"{label}必须大于 0")
        return number

    @staticmethod
    def _clean_client_id(payload: dict[str, Any]) -> Optional[str]:
        raw = payload.get("client_order_id", payload.get("order_id"))
        if raw is None or raw == "":
            return None
        if not isinstance(raw, str):
            raise ValidationError("自定义单号必须是字符串")
        order_id = raw.strip()
        if not order_id:
            return None
        if len(order_id) > 64:
            raise ValidationError("自定义单号最长 64 个字符")
        return order_id

    @staticmethod
    def _normalize_order_type(payload: dict[str, Any]) -> str:
        raw = payload.get("order_type", payload.get("type", "limit"))
        if not isinstance(raw, str):
            raise ValidationError("订单类型无效")
        order_type = raw.strip().lower().replace("-", "_")
        aliases = {
            "normal": "limit",
            "ordinary": "limit",
            "limit_order": "limit",
            "ice": "iceberg",
            "iceberg_order": "iceberg",
            "fok_order": "fok",
            "fill_or_kill": "fok",
            "fillorkill": "fok",
        }
        order_type = aliases.get(order_type, order_type)

        # Convenience flags for plain JSON callers.
        if payload.get("fok") is True or str(payload.get("time_in_force", "")).upper() == "FOK":
            order_type = "fok"
        elif payload.get("iceberg") is True and order_type != "fok":
            order_type = "iceberg"

        if order_type not in ORDER_TYPES:
            raise ValidationError("订单类型只能是 limit、iceberg 或 fok")
        return order_type

    def _parse_order(
        self, payload: Any
    ) -> tuple[str, str, int, int, Optional[int], Optional[str]]:
        if not isinstance(payload, dict):
            raise ValidationError("请求内容必须是 JSON 对象")

        side = payload.get("side")
        if not isinstance(side, str) or side.strip().lower() not in SIDES:
            raise ValidationError("side 只能是 buy 或 sell")
        side = side.strip().lower()

        price = self._positive_int(payload, ("price", "order_price"), "价格")
        quantity = self._positive_int(payload, ("quantity", "qty", "order_quantity"), "数量")
        assert price is not None and quantity is not None

        order_type = self._normalize_order_type(payload)
        display_quantity = self._positive_int(
            payload,
            ("display_quantity", "display_qty", "peak_quantity", "peak_size"),
            "单次展示量",
            required=False,
        )

        if order_type == "iceberg":
            if display_quantity is None:
                raise ValidationError("冰山单必须填写正整数单次展示量")
            if display_quantity > quantity:
                raise ValidationError("单次展示量不能大于订单总数量")
        elif order_type == "fok" and display_quantity is not None:
            raise ValidationError("FOK 单不设置单次展示量；它可以吃入对手冰山单的补量")
        elif order_type == "limit" and display_quantity is not None:
            # A limit order with a peak/display size is operationally an iceberg
            # order.  Accept this common API encoding in addition to order_type.
            if display_quantity > quantity:
                raise ValidationError("单次展示量不能大于订单总数量")
            order_type = "iceberg"

        client_id = self._clean_client_id(payload)
        return side, order_type, price, quantity, display_quantity, client_id

    # ------------------------------------------------------------------
    # Event helpers
    # ------------------------------------------------------------------
    def _add_event(self, event_type: str, message: str, **data: Any) -> dict[str, Any]:
        self.event_seq += 1
        event = {
            "sequence": self.event_seq,
            "type": event_type,
            "message": message,
            "data": data,
            "created_at": time.time(),
        }
        self.events.append(event)
        # The event stream is a convenience view; never let it grow without bound.
        if len(self.events) > 300:
            self.events = self.events[-300:]
        return event

    # ------------------------------------------------------------------
    # Public operations
    # ------------------------------------------------------------------
    def submit_order(self, payload: Any) -> dict[str, Any]:
        side, order_type, price, quantity, display_quantity, client_id = self._parse_order(payload)

        with self._lock:
            if client_id and client_id in self.orders:
                raise ConflictError(f"单号 {client_id} 已存在")

            self.order_seq += 1
            created_seq = self.order_seq
            if client_id:
                order_id = client_id
            else:
                order_id = f"O-{created_seq:04d}"
                while order_id in self.orders:
                    self.order_seq += 1
                    created_seq = self.order_seq
                    order_id = f"O-{created_seq:04d}"

            initial_visible = quantity
            if order_type == "iceberg" and display_quantity is not None:
                initial_visible = min(display_quantity, quantity)

            order = Order(
                id=order_id,
                side=side,
                order_type=order_type,
                price=price,
                quantity=quantity,
                remaining_quantity=quantity,
                created_seq=created_seq,
                display_quantity=display_quantity,
                visible_quantity=initial_visible,
            )

            # FOK preflight is based on total remaining size, including hidden
            # iceberg reserve.  No book/trade mutation occurs before this check.
            if order_type == "fok" and self._available_quantity(order) < quantity:
                order.status = "cancelled"
                order.cancel_reason = "FOK_INSUFFICIENT_LIQUIDITY"
                self.orders[order_id] = order
                self._add_event(
                    "fok_cancelled",
                    f"FOK 单 {order_id} 无法在限价 {price} 内整笔成交，已整单撤销；盘口与成交不变",
                    order_id=order_id,
                    price=price,
                    quantity=quantity,
                    available_quantity=self._available_quantity(order),
                )
                return {
                    "accepted": True,
                    "filled": False,
                    "fok_cancelled": True,
                    "order": self._order_dict(order),
                    "state": self.snapshot(),
                }

            self.orders[order_id] = order
            side_label = "买入" if side == "buy" else "卖出"
            type_label = {"limit": "限价单", "iceberg": "冰山单", "fok": "FOK"}[order_type]
            self._add_event(
                "order_accepted",
                f"{type_label} {order_id}：{side_label} {quantity} @ {price}",
                order_id=order_id,
            )

            self._match(order)

            if order.remaining_quantity == 0:
                order.status = "filled"
                self._add_event("order_filled", f"订单 {order_id} 已全部成交", order_id=order_id)
            else:
                if order_type == "fok":
                    # The preflight makes this unreachable; keep it as a strict
                    # invariant guard rather than leaving a partial FOK resting.
                    raise ApiError("FOK 撮合后仍有剩余，已停止以避免部分成交", 500)
                order.visible_quantity = min(
                    order.display_quantity or order.remaining_quantity,
                    order.remaining_quantity,
                )
                self._enqueue(order)
                order.status = "partially_filled" if order.filled_quantity else "open"
                self._add_event(
                    "order_resting",
                    f"订单 {order_id} 未成交余量 {order.remaining_quantity} 已入簿",
                    order_id=order_id,
                )

            return {
                "accepted": True,
                "filled": order.remaining_quantity == 0,
                "fok_cancelled": False,
                "order": self._order_dict(order),
                "state": self.snapshot(),
            }

    def cancel_order(self, order_id: str) -> dict[str, Any]:
        with self._lock:
            order = self.orders.get(order_id)
            if order is None:
                raise NotFoundError(f"找不到订单 {order_id}")
            if order.status in ("filled", "cancelled"):
                raise ConflictError(f"订单 {order_id} 当前状态为 {order.status}，不能撤单")

            book = self.bids if order.side == "buy" else self.asks
            queue = book.get(order.price)
            if queue is not None:
                try:
                    queue.remove(order_id)
                except ValueError:
                    pass
                if not queue:
                    book.pop(order.price, None)

            order.status = "cancelled"
            order.cancel_reason = "USER_CANCELLED"
            self._add_event("order_cancelled", f"订单 {order_id} 已撤销，排队位置移除", order_id=order_id)
            return {"accepted": True, "order": self._order_dict(order), "state": self.snapshot()}

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            best_bid = max(self.bids) if self.bids else None
            best_ask = min(self.asks) if self.asks else None
            return {
                "stats": {
                    "order_count": len(self.orders),
                    "open_order_count": sum(
                        1 for order in self.orders.values() if order.status in ("open", "partially_filled")
                    ),
                    "trade_count": len(self.trades),
                    "best_bid": best_bid,
                    "best_ask": best_ask,
                    "spread": (best_ask - best_bid) if best_bid is not None and best_ask is not None else None,
                },
                "orders": [
                    self._order_dict(order)
                    for order in sorted(self.orders.values(), key=lambda item: item.created_seq)
                ],
                "trades": [self._trade_dict(trade) for trade in self.trades],
                "book": self._book_snapshot_locked(),
                "events": [dict(event) for event in reversed(self.events)],
            }

    # ------------------------------------------------------------------
    # Matching internals
    # ------------------------------------------------------------------
    def _enqueue(self, order: Order) -> None:
        book = self.bids if order.side == "buy" else self.asks
        book.setdefault(order.price, deque()).append(order.id)

    def _available_quantity(self, order: Order) -> int:
        book = self.asks if order.side == "buy" else self.bids
        available = 0
        for price, queue in book.items():
            if order.side == "buy" and price > order.price:
                continue
            if order.side == "sell" and price < order.price:
                continue
            for order_id in queue:
                available += self.orders[order_id].remaining_quantity
        return available

    def _match(self, incoming: Order) -> None:
        while incoming.remaining_quantity > 0:
            if incoming.side == "buy":
                if not self.asks:
                    break
                price = min(self.asks)
                if price > incoming.price:
                    break
                book = self.asks
            else:
                if not self.bids:
                    break
                price = max(self.bids)
                if price < incoming.price:
                    break
                book = self.bids

            queue = book.get(price)
            if queue is None:
                continue
            if not queue:
                book.pop(price, None)
                continue

            maker = self.orders[queue[0]]
            if maker.status not in ("open", "partially_filled") or maker.remaining_quantity <= 0:
                queue.popleft()
                if not queue:
                    book.pop(price, None)
                continue

            if maker.visible_quantity <= 0:
                # Defensive refill for an unexpected invariant violation.
                if maker.order_type == "iceberg" and maker.display_quantity:
                    maker.visible_quantity = min(maker.display_quantity, maker.remaining_quantity)
                else:
                    maker.visible_quantity = maker.remaining_quantity
                if maker.visible_quantity <= 0:
                    queue.popleft()
                    if not queue:
                        book.pop(price, None)
                    continue

            trade_quantity = min(incoming.remaining_quantity, maker.visible_quantity)
            self._execute_trade(incoming, maker, price, trade_quantity, queue, book)

    def _execute_trade(
        self,
        incoming: Order,
        maker: Order,
        price: int,
        quantity: int,
        queue: Deque[str],
        book: dict[int, Deque[str]],
    ) -> None:
        if incoming.side == "buy":
            buy_order, sell_order = incoming, maker
        else:
            buy_order, sell_order = maker, incoming

        self.trade_seq += 1
        trade = Trade(
            sequence=self.trade_seq,
            trade_id=f"T-{self.trade_seq:04d}",
            buy_order_id=buy_order.id,
            sell_order_id=sell_order.id,
            price=price,
            quantity=quantity,
            maker_order_id=maker.id,
            taker_order_id=incoming.id,
        )
        self.trades.append(trade)

        incoming.remaining_quantity -= quantity
        incoming.filled_quantity += quantity
        maker.remaining_quantity -= quantity
        maker.filled_quantity += quantity
        maker.visible_quantity -= quantity

        self._add_event(
            "trade",
            f"{trade.trade_id}：买单 {trade.buy_order_id} / 卖单 {trade.sell_order_id} "
            f"成交 {quantity} @ {price}（对手挂单价）",
            trade_id=trade.trade_id,
            buy_order_id=trade.buy_order_id,
            sell_order_id=trade.sell_order_id,
            price=price,
            quantity=quantity,
        )

        if maker.remaining_quantity == 0:
            maker.status = "filled"
            if queue and queue[0] == maker.id:
                queue.popleft()
            self._add_event("maker_filled", f"挂单 {maker.id} 已全部成交", order_id=maker.id)
        elif maker.visible_quantity == 0:
            if maker.order_type == "iceberg" and maker.display_quantity is not None:
                refreshed = min(maker.display_quantity, maker.remaining_quantity)
                maker.visible_quantity = refreshed
                # The exhausted displayed slice loses time priority.  Move the
                # whole order to the tail of this price level's FIFO queue.
                if queue and queue[0] == maker.id:
                    queue.rotate(-1)
                self._add_event(
                    "iceberg_refilled",
                    f"冰山单 {maker.id} 展示量耗尽，补出 {refreshed} 并转到 {price} 档位队尾；"
                    "当前来单继续撮合",
                    order_id=maker.id,
                    price=price,
                    visible_quantity=refreshed,
                    queue=list(queue),
                )
            else:
                # A normal order's visible quantity is its full remainder, so
                # visible zero with positive remaining should be impossible.
                maker.visible_quantity = maker.remaining_quantity

        if price in book and not book[price]:
            book.pop(price, None)

    # ------------------------------------------------------------------
    # Serialization
    # ------------------------------------------------------------------
    def _order_dict(self, order: Order) -> dict[str, Any]:
        return {
            "id": order.id,
            "side": order.side,
            "order_type": order.order_type,
            "price": order.price,
            "quantity": order.quantity,
            "filled_quantity": order.filled_quantity,
            "remaining_quantity": order.remaining_quantity,
            "display_quantity": order.display_quantity,
            "visible_quantity": order.visible_quantity,
            "hidden_quantity": order.hidden_quantity,
            "status": order.status,
            "cancel_reason": order.cancel_reason,
            "created_seq": order.created_seq,
            "created_at": order.created_at,
        }

    def _trade_dict(self, trade: Trade) -> dict[str, Any]:
        return {
            "sequence": trade.sequence,
            "trade_id": trade.trade_id,
            "buy_order_id": trade.buy_order_id,
            "sell_order_id": trade.sell_order_id,
            "price": trade.price,
            "quantity": trade.quantity,
            "maker_order_id": trade.maker_order_id,
            "taker_order_id": trade.taker_order_id,
            "executed_at": trade.executed_at,
        }

    def _queue_entry_locked(self, order_id: str) -> dict[str, Any]:
        order = self.orders[order_id]
        return {
            "order_id": order.id,
            "side": order.side,
            "order_type": order.order_type,
            "price": order.price,
            "visible_quantity": order.visible_quantity,
            "display_quantity": order.display_quantity,
            "remaining_quantity": order.remaining_quantity,
            "hidden_quantity": order.hidden_quantity,
            "status": order.status,
        }

    def _level_locked(self, price: int, queue: Deque[str]) -> dict[str, Any]:
        entries = [self._queue_entry_locked(order_id) for order_id in queue]
        return {
            "price": price,
            "visible_quantity": sum(entry["visible_quantity"] for entry in entries),
            "queue": entries,
        }

    def _book_snapshot_locked(self) -> dict[str, list[dict[str, Any]]]:
        bids = [
            self._level_locked(price, self.bids[price])
            for price in sorted(self.bids, reverse=True)
            if self.bids[price]
        ]
        asks = [
            self._level_locked(price, self.asks[price])
            for price in sorted(self.asks)
            if self.asks[price]
        ]
        return {"bids": bids, "asks": asks}
