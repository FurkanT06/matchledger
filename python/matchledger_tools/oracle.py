"""A deliberately simple, independent list/scanning matching reference.

No production C++/Java implementation, parser, state, or result is used to
compute expected outcomes. Prices and quantities are integers throughout.
"""

from __future__ import annotations

from copy import deepcopy
import re


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z", re.ASCII)
_POSITIVE = re.compile(r"[1-9][0-9]*\Z", re.ASCII)
MAX_LINE_BYTES = 1024
MAX_PRICE = 1_000_000_000
MAX_QUANTITY = 1_000_000


def _identifier(value):
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _number(value, maximum):
    if len(value) > 10 or not _POSITIVE.fullmatch(value):
        return None
    number = int(value)
    return number if number <= maximum else None


def parse_command(line):
    """Parse one LF-free logical line; return normalized tuple or None.

    The native transport removes the LF framing byte. CR, embedded LF, extra
    fields, whitespace coercion, noncanonical integers and non-ASCII IDs are
    not accepted by the protocol.
    """
    if not isinstance(line, str) or "\n" in line or "\r" in line:
        return None
    try:
        if len(line.encode("utf-8")) > MAX_LINE_BYTES:
            return None
    except UnicodeEncodeError:
        return None
    fields = line.split("\t")
    verb = fields[0]
    if verb in {"STATE", "STATS", "PING"}:
        return (verb,) if len(fields) == 1 else None
    if verb == "BOOK" and len(fields) == 2:
        depth = _number(fields[1], 100)
        return (verb, depth) if depth is not None else None
    if verb == "ORDER" and len(fields) == 2 and _identifier(fields[1]):
        return tuple(fields)
    if verb == "CANCEL" and len(fields) == 3 and all(map(_identifier, fields[1:])):
        return tuple(fields)
    if verb == "ADD" and len(fields) == 7:
        _, request, order, side, raw_price, raw_quantity, tif = fields
        price, quantity = _number(raw_price, MAX_PRICE), _number(raw_quantity, MAX_QUANTITY)
        if (_identifier(request) and _identifier(order) and side in {"BUY", "SELL"}
                and tif in {"GTC", "IOC"} and price is not None and quantity is not None):
            return verb, request, order, side, price, quantity, tif
    return None


class ReferenceEngine:
    """Reference state machine using list scans rather than price-level trees."""

    def __init__(self, max_active=4096, max_commands=100000):
        if type(max_active) is not int or max_active < 0:
            raise ValueError("max_active must be a nonnegative integer")
        if type(max_commands) is not int or max_commands < 0:
            raise ValueError("max_commands must be a nonnegative integer")
        self.max_active, self.max_commands = max_active, max_commands
        self.sequence = 0
        self._active = []
        self._seen = set()
        self._requests = {}
        self._trades = 0
        self._matched = 0
        self._submitted = 0
        self._cancelled = 0
        self._expired = 0

    def _mutation(self, request, order, code="OK", *, recorded=True):
        return {
            "ok": code == "OK", "code": code, "request_id": request,
            "order_id": order, "sequence": self.sequence, "replayed": False,
            "recorded": recorded, "status": "REJECTED", "filled": 0,
            "remaining": 0, "cancelled": 0, "expired": 0, "trades": [],
        }

    def _stats(self):
        return {
            "ok": True, "code": "OK", "sequence": self.sequence,
            "active_orders": len(self._active), "seen_orders": len(self._seen),
            "recorded_requests": len(self._requests), "trades": self._trades,
            "matched_quantity": self._matched, "submitted_quantity": self._submitted,
            "cancelled_quantity": self._cancelled, "expired_quantity": self._expired,
            "open_quantity": sum(order["remaining"] for order in self._active),
        }

    def state(self):
        """Return a detached, deterministically ordered full public STATE."""
        orders = sorted(self._active, key=lambda order: (
            0 if order["side"] == "BUY" else 1,
            -order["price"] if order["side"] == "BUY" else order["price"],
            order["arrival_sequence"],
        ))
        return {"ok": True, "code": "OK", "sequence": self.sequence,
                "orders": deepcopy(orders), "stats": self._stats()}

    def _book(self, depth):
        sides = {}
        for side, name in (("BUY", "bids"), ("SELL", "asks")):
            prices = sorted({o["price"] for o in self._active if o["side"] == side},
                            reverse=side == "BUY")[:depth]
            levels = []
            for price in prices:
                members = [o for o in self._active if o["side"] == side and o["price"] == price]
                levels.append({"price": price,
                               "quantity": sum(o["remaining"] for o in members),
                               "orders": len(members)})
            sides[name] = levels
        return {"ok": True, "code": "OK", "sequence": self.sequence,
                "depth": depth, **sides}

    def _add(self, command):
        _, request, order_id, side, price, quantity, tif = command
        if order_id in self._seen:
            return self._mutation(request, order_id, "ORDER_ID_USED")
        if tif == "GTC" and len(self._active) >= self.max_active:
            return self._mutation(request, order_id, "ACTIVE_LIMIT")
        result = self._mutation(request, order_id)
        self._seen.add(order_id)
        self._submitted += quantity
        left = quantity
        while left:
            candidates = [o for o in self._active if o["side"] != side and (
                o["price"] <= price if side == "BUY" else o["price"] >= price)]
            if not candidates:
                break
            # The scanning oracle deliberately does not mirror the production
            # map/list/handle representation.
            maker = min(candidates, key=lambda o: (
                o["price"] if side == "BUY" else -o["price"], o["arrival_sequence"]))
            executed = min(left, maker["remaining"])
            result["trades"].append({"maker_id": maker["order_id"], "taker_id": order_id,
                                     "price": maker["price"], "quantity": executed})
            left -= executed
            maker["remaining"] -= executed
            self._matched += executed
            self._trades += 1
            if not maker["remaining"]:
                self._active.remove(maker)
        result["filled"] = quantity - left
        if not left:
            result["status"] = "FILLED"
        elif tif == "IOC":
            result["status"] = "PARTIALLY_FILLED_EXPIRED" if result["filled"] else "EXPIRED"
            result["expired"] = left
            self._expired += left
        else:
            self._active.append({"order_id": order_id, "side": side, "price": price,
                                 "remaining": left, "arrival_sequence": self.sequence})
            result["remaining"] = left
            result["status"] = "PARTIALLY_FILLED" if result["filled"] else "RESTING"
        return result

    def _cancel(self, command):
        _, request, order_id = command
        if order_id not in self._seen:
            return self._mutation(request, order_id, "UNKNOWN_ORDER")
        order = next((o for o in self._active if o["order_id"] == order_id), None)
        if order is None:
            return self._mutation(request, order_id, "ORDER_NOT_ACTIVE")
        result = self._mutation(request, order_id)
        result["status"] = "CANCELLED"
        result["cancelled"] = order["remaining"]
        self._cancelled += order["remaining"]
        self._active.remove(order)
        return result

    def handle(self, line):
        """Evaluate one logical command without its transport LF terminator."""
        command = parse_command(line)
        if command is None:
            return {"ok": False, "code": "INVALID_COMMAND", "sequence": self.sequence}
        verb = command[0]
        if verb == "STATE":
            return self.state()
        if verb == "STATS":
            return self._stats()
        if verb == "PING":
            return {"ok": True, "code": "OK", "sequence": self.sequence}
        if verb == "BOOK":
            return self._book(command[1])
        if verb == "ORDER":
            order_id = command[1]
            order = next((o for o in self._active if o["order_id"] == order_id), None)
            if order is not None:
                return {"ok": True, "code": "OK", "sequence": self.sequence,
                        "order": deepcopy(order)}
            return {"ok": False, "code": "ORDER_NOT_ACTIVE" if order_id in self._seen else "UNKNOWN_ORDER",
                    "sequence": self.sequence, "order_id": order_id}
        request, order_id = command[1:3]
        prior = self._requests.get(request)
        if prior is not None:
            if command != prior[0]:
                return self._mutation(request, order_id, "REQUEST_CONFLICT", recorded=False)
            result = deepcopy(prior[1])
            result["replayed"] = True
            return result
        if len(self._requests) >= self.max_commands:
            return self._mutation(request, order_id, "COMMAND_LIMIT", recorded=False)
        self.sequence += 1
        result = self._add(command) if verb == "ADD" else self._cancel(command)
        self._requests[request] = command, deepcopy(result)
        self.check_invariants()
        return result

    def check_invariants(self):
        """Explicit checks remain enabled under python -O."""
        active_ids = [o["order_id"] for o in self._active]
        if len(active_ids) != len(set(active_ids)) or not set(active_ids) <= self._seen:
            raise RuntimeError("Reference invariant: active identities")
        if len(self._active) > self.max_active:
            raise RuntimeError("Reference invariant: active capacity")
        if len(self._requests) != self.sequence or self.sequence > self.max_commands:
            raise RuntimeError("Reference invariant: recorded sequence")
        if any(type(o["remaining"]) is not int or o["remaining"] <= 0 for o in self._active):
            raise RuntimeError("Reference invariant: positive remaining quantity")
        bids = [o["price"] for o in self._active if o["side"] == "BUY"]
        asks = [o["price"] for o in self._active if o["side"] == "SELL"]
        if bids and asks and max(bids) >= min(asks):
            raise RuntimeError("Reference invariant: resting book is crossed")
        stats = self._stats()
        if self._submitted != 2 * self._matched + self._cancelled + self._expired + stats["open_quantity"]:
            raise RuntimeError("Reference invariant: quantity conservation")
